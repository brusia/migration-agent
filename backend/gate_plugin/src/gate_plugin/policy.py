"""Command Policy (`pre_tool_call`): deterministic rules on terminal, git, file writes and network.

What parsing can and cannot guarantee:
- Commands from the fixed allowlist that do not run arbitrary code (git, ls, cp, curl, ...) are checked
  argument by argument: write targets stay in the repository, hosts are in `network.allowed_hosts`, pushes
  go only to `agent-<project>`. Anything the parser cannot pin down (expansions, heredocs, unknown options of
  git) is refused rather than guessed.
- Code runners (python, uv, pytest, awk, sed, ...) execute code no parser can follow. They are allowed only
  when the terminal is an isolated sandbox (see `sandbox.py`); otherwise every call asks the engineer.
GATE statuses do not depend on this module: they live in the plugin's ledger (see `ledger.py`).
Complements Hermes' built-in dangerous-command detection; it does not replace it. An unexpected error in the
caller is turned into a block (fail closed).
"""

from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

from .settings import Settings
from .state import GATES, PROJECT_NAME_RE, StateWriter, parse_gate_statuses

FILE_WRITE_TOOLS = ("write_file", "patch")
ALWAYS_BLOCKED_TOOLS = {"execute_code": "execute_code bypasses Command Policy; use the terminal tool instead"}
NETWORK_TOOLS_BLOCKED = {"web_search": "web search leaves the perimeter"}
STDIN_ACTIONS = {"write", "submit"}
URL_ARG_KEYS = ("url", "urls", "href")
EXEC_RULE_PREFIX = "gate_plugin_exec:"

_URL_RE = re.compile(r"\b(?:https?|ssh|git|ftp|s3|wss?)://[^\s'\"<>|;]+")
# scp-like remote in the repository position: [user@]host:path.
_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?([^@/\s:]+):(?!//)")
_ENV_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=")
_DANGEROUS_ENV_RE = re.compile(
    r"^(GIT_\w*|LD_\w*|DYLD_\w*|PATH|HOME|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|PROMPT_COMMAND|IFS|PYTHON\w*|"
    r"PIP_\w*|UV_\w*|CURL_HOME|WGETRC|SSH_\w*|HTTPS?_PROXY|ALL_PROXY|NO_PROXY|https?_proxy|all_proxy|no_proxy)$"
)
_OPERATORS = {";", "&&", "||", "|", "&", "|&", "\n", "(", ")", ";;"}
_REDIRECT_OP_RE = re.compile(r"^\d*(?:>>?|>\||&>>?|>&|<>)$")
_INPUT_OP_RE = re.compile(r"^\d*(?:<|<&)$")
_GLOB_CHARS = set("*?[")

_WRITE_COMMANDS = {"cp", "mv", "mkdir", "touch", "tee", "ln", "rm", "rmdir", "truncate", "install"}
# Options whose value (`-o x`, `-ox`, `--output=x`) is a file the program writes.
_OUTPUT_OPTIONS = {
    "sort": ("-o", "--output"),
    "tree": ("-o",),
    "dot": ("-o",),
    "mmdc": ("-o", "--output"),
    "curl": ("-o", "--output", "-D", "--dump-header", "-c", "--cookie-jar", "--trace", "--trace-ascii",
             "--stderr", "--libcurl", "--etag-save", "--hsts", "--alt-svc"),
    "wget": ("-O", "--output-document", "-o", "--output-file", "-a", "--append-output", "-P",
             "--directory-prefix"),
}
_FIND_FORBIDDEN = {"-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"}


@dataclass(frozen=True)
class _HttpClient:
    name: str
    forbidden: frozenset[str]
    value_opts: frozenset[str]  # every option that takes a value, outputs and hosts included
    output_opts: frozenset[str]
    host_opts: frozenset[str] = frozenset()


_CURL_OUTPUTS = frozenset(_OUTPUT_OPTIONS["curl"])
_WGET_OUTPUTS = frozenset(_OUTPUT_OPTIONS["wget"])
_HTTP_CLIENTS = {
    "curl": _HttpClient(
        "curl",
        forbidden=frozenset({"-K", "--config", "--connect-to", "--resolve", "--doh-url", "--unix-socket",
                             "--abstract-unix-socket", "-q", "--disable", "-x", "--proxy", "--preproxy",
                             "--socks4", "--socks4a", "--socks5", "--socks5-hostname"}),
        value_opts=_CURL_OUTPUTS | {
            "-d", "--data", "--data-raw", "--data-binary", "--data-urlencode", "--data-ascii", "-H", "--header",
            "-X", "--request", "-u", "--user", "-A", "--user-agent", "-e", "--referer", "-F", "--form",
            "--form-string", "-b", "--cookie", "-T", "--upload-file", "-w", "--write-out", "-m", "--max-time",
            "--retry", "--retry-delay", "--connect-timeout", "-r", "--range", "-E", "--cert", "--key", "--cacert",
            "--capath", "--url", "-z", "--time-cond", "--limit-rate", "-C", "--continue-at", "--max-filesize",
            "--json", "-K", "--config", "-x", "--proxy", "--preproxy", "--connect-to", "--resolve", "--doh-url",
            "--unix-socket", "--abstract-unix-socket", "--socks4", "--socks4a", "--socks5", "--socks5-hostname",
            "-Y", "--speed-limit", "-y", "--speed-time", "-Q", "--quote", "--interface", "--local-port",
        },
        output_opts=_CURL_OUTPUTS,
        host_opts=frozenset({"--url", "-e", "--referer"}),
    ),
    "wget": _HttpClient(
        "wget",
        forbidden=frozenset({"-i", "--input-file", "-e", "--execute", "--config", "-B", "--base", "--use-askpass"}),
        value_opts=_WGET_OUTPUTS | {
            "-U", "--user-agent", "--header", "-t", "--tries", "-T", "--timeout", "--post-data", "--post-file",
            "--body-data", "--body-file", "--method", "--user", "--password", "--http-user", "--http-password",
            "-Q", "--quota", "-w", "--wait", "-l", "--level", "-i", "--input-file", "-e", "--execute", "--config",
            "-B", "--base", "--use-askpass",
        },
        output_opts=_WGET_OUTPUTS,
    ),
}

GIT_SUBCOMMANDS = {
    "add", "blame", "branch", "checkout", "clone", "commit", "config", "describe", "diff", "fetch", "grep", "init",
    "log", "ls-files", "ls-remote", "merge", "mv", "pull", "push", "remote", "restore", "rev-parse", "rm",
    "show", "stash", "status", "switch", "tag",
}
_GIT_NETWORK = {"clone", "fetch", "pull", "push", "ls-remote"}
_GIT_GLOBAL_FLAGS = {"--no-pager", "-P", "--paginate", "-p", "--no-optional-locks"}
_GIT_FORBIDDEN_OPTION_PREFIXES = ("--output", "--exec", "--upload-pack", "--receive-pack", "--config")
_GIT_CONFIG_READ = {"--get", "--get-all", "--get-regexp", "-l", "--list", "--show-origin", "--show-scope"}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str = ""
    reason: str = ""
    # Set when the call may run only after the engineer approves it (code runner outside a sandbox).
    approval_key: str = ""

    @classmethod
    def allow(cls) -> Decision:
        return cls(True)

    @classmethod
    def block(cls, rule: str, reason: str) -> Decision:
        return cls(False, rule, reason)

    @classmethod
    def ask(cls, rule: str, reason: str, key: str) -> Decision:
        return cls(True, rule, reason, EXEC_RULE_PREFIX + key)

    def message(self) -> str:
        return f"BLOCKED by gate_plugin Command Policy ({self.rule}): {self.reason}"


def host_git(repo_root: Path, *args: str) -> list[str]:
    """A git command line for the host that ignores code-running settings the sandbox may have put in .git/config."""
    return ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.sshCommand=false",
            "-C", str(repo_root), *args]


def current_branch(repo_root: Path) -> str:
    try:
        out = subprocess.run(host_git(repo_root, "rev-parse", "--abbrev-ref", "HEAD"),
                             capture_output=True, text=True, timeout=2, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def _committed_file(repo_root: Path, rev: str, path: str) -> str | None:
    try:
        out = subprocess.run(host_git(repo_root, "show", f"{rev}:{path}"),
                             capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def expansion_problem(command: str) -> str | None:
    """Shell features whose result a parser cannot know: substitutions, parameter/brace expansion, heredocs."""
    quote = ""
    i, n = 0, len(command)
    brace_depth, brace_has_list = 0, False
    while i < n:
        ch = command[i]
        nxt = command[i + 1] if i + 1 < n else ""
        if ch == "\\" and quote != "'":
            i += 2
            continue
        if quote == "'":
            quote = "" if ch == "'" else quote
        elif ch == "`":
            return "command substitution"
        elif ch == "$" and nxt and (nxt.isalnum() or nxt in "_{(['\"?$!#@*-"):
            return "command substitution" if nxt == "(" else "shell expansion"
        elif quote == '"':
            quote = "" if ch == '"' else quote
        elif ch in "'\"":
            quote = ch
        elif ch in "<>" and nxt == "(":
            return "process substitution"
        elif ch == "<" and nxt == "<":
            return "heredoc"
        elif ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth:
            brace_depth -= 1
            if brace_has_list:
                return "brace expansion"
        elif brace_depth and (ch == "," or (ch == "." and nxt == ".")):
            brace_has_list = True
        i += 1
    return None


def tokenize(command: str) -> list[str]:
    lexer = shlex.shlex(command.replace("\\\n", ""), posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _split_segments(tokens: list[str]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _OPERATORS:
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _parse_options(args: list[str], value_opts: frozenset[str]) -> Iterable[tuple[str | None, str]]:
    """(option, value) pairs of a getopt-style command line; positionals come as (None, arg).

    Short clusters are split (`-sSo out` is -s, -S, -o out); an unknown long option is reported without a value.
    """
    i = 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            yield from ((None, a) for a in args[i:])
            return
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if not eq and name in value_opts:
                value, i = (args[i] if i < len(args) else ""), i + 1
            yield name, value
        elif arg.startswith("-") and arg != "-":
            for j, letter in enumerate(arg[1:], start=1):
                option = "-" + letter
                if option in value_opts:
                    rest = arg[j + 1:]
                    if not rest:
                        rest, i = (args[i] if i < len(args) else ""), i + 1
                    yield option, rest
                    break
                yield option, ""
        else:
            yield None, arg


class CommandPolicy:
    def __init__(self, settings: Settings, repo_root: Callable[[], Path],
                 branch_reader: Callable[[Path], str] = current_branch, *,
                 state: Callable[[], StateWriter] | None = None,
                 sandbox_problem: Callable[[], str | None] = lambda: "sandbox not configured",
                 committed_file: Callable[[Path, str, str], str | None] = _committed_file) -> None:
        self.settings = settings
        self._deny = [re.compile(p) for p in settings.deny_patterns]
        self._repo_root = repo_root
        self._branch_reader = branch_reader
        self._state = state
        self._sandbox_problem = sandbox_problem
        self._committed_file = committed_file

    @property
    def repo_root(self) -> Path:
        return self._repo_root().resolve()

    # --- entry point -------------------------------------------------------------------------------

    def check(self, tool_name: str, args: Mapping[str, Any]) -> Decision:
        if tool_name in ALWAYS_BLOCKED_TOOLS:
            return Decision.block("tool", ALWAYS_BLOCKED_TOOLS[tool_name])
        if tool_name in NETWORK_TOOLS_BLOCKED and not self.settings.allowed_hosts:
            return Decision.block("network", NETWORK_TOOLS_BLOCKED[tool_name])
        if decision := self._check_url_args(args):
            return decision
        if tool_name == "terminal":
            return self.check_terminal(str(args.get("command") or ""), args.get("workdir"))
        if tool_name in FILE_WRITE_TOOLS:
            return self.check_file_write(tool_name, args)
        if tool_name == "process_manage" and args.get("action") in STDIN_ACTIONS:
            return self._runner_decision(["process stdin"], "process_stdin")
        return Decision.allow()

    # --- paths -------------------------------------------------------------------------------------

    def _to_host(self, raw: str) -> str:
        terminal_root = self.settings.terminal_root.rstrip("/")
        if terminal_root and (raw == terminal_root or raw.startswith(terminal_root + "/")):
            return str(self.repo_root) + raw[len(terminal_root):]
        return raw

    def inside_repo(self, raw: str | Path, base: Path | None = None) -> bool:
        path = Path(self._to_host(str(raw))).expanduser()
        if not path.is_absolute():
            path = (base or self.repo_root) / path
        try:
            path.resolve().relative_to(self.repo_root)
        except ValueError:
            return False
        return True

    def _host_path(self, raw: str) -> Path:
        path = Path(self._to_host(raw)).expanduser()
        return path if path.is_absolute() else self.repo_root / path

    def _write_target_problem(self, raw: str, bases: list[Path]) -> str | None:
        """Why *raw* is not a safe write target inside the repository from any of the candidate cwds."""
        if not raw or set(raw) & _GLOB_CHARS:
            return f"{raw!r}: write targets must be literal paths (no globs)"
        host = self._to_host(raw)
        if host.startswith("~"):
            return f"{raw!r} is outside the project repository"
        if not PurePosixPath(host).is_absolute():
            depth = 0
            for part in PurePosixPath(host).parts:
                depth += -1 if part == ".." else 0 if part == "." else 1
                if depth < 0:  # the real cwd may be deeper than we know: never climb above it
                    return f"{raw!r} climbs above the working directory; use a path from the repository root"
        if not all(self.inside_repo(host, base) for base in bases):
            return f"{raw!r} is outside the project repository"
        if self._in_git_dir(host, bases):
            return f"{raw!r} is inside .git (hooks and config are not writable)"
        return None

    def _in_git_dir(self, raw: str, bases: list[Path]) -> bool:
        git_dir = self.repo_root / ".git"
        for base in bases:
            path = Path(raw) if Path(raw).is_absolute() else base / raw
            try:
                path.resolve().relative_to(git_dir)
            except ValueError:
                continue
            return True
        return False

    def _state_file_project(self, raw: str) -> str | None:
        path = self._host_path(raw).resolve()
        if path.parent == (self.repo_root / "agent-state").resolve() and path.suffix == ".md":
            return path.stem
        return None

    # --- file tools --------------------------------------------------------------------------------

    def check_file_write(self, tool_name: str, args: Mapping[str, Any]) -> Decision:
        patch_text = args.get("patch")
        paths = [str(args["path"])] if args.get("path") else []
        if isinstance(patch_text, str):
            paths += re.findall(r"^\*\*\* (?:Update|Add|Delete) File:\s*(.+?)\s*$", patch_text, re.MULTILINE)
            paths += [p for m in re.findall(r"^\*\*\* Move (?:File|to):\s*(.+?)\s*$", patch_text, re.MULTILINE)
                      for p in m.split("->")]
        for path in (p.strip() for p in paths):
            if not self.inside_repo(path):
                return Decision.block("write_outside_repo", f"{path!r} is outside the project repository")
            if self._in_git_dir(self._to_host(path), [self.repo_root]):
                return Decision.block("write_git_dir", f"{path!r} is inside .git (hooks and config are not writable)")
        projects = {m for p in paths if (m := self._state_file_project(p.strip()))}
        for project in projects:
            if decision := self._check_state_edit(project, args):
                return decision
        return Decision.allow()

    def _check_state_edit(self, project: str, args: Mapping[str, Any]) -> Decision | None:
        """Early, explicit refusal of a tracker edit; the ledger restores the file after any tool anyway."""
        if self._state is None or not PROJECT_NAME_RE.match(project):
            return None
        truth = self._state().ledger.statuses(project)
        texts = [args.get("content"), args.get("new_string"), args.get("patch")]
        for text in (str(t) for t in texts if t):
            lines = [line.removeprefix("+") for line in text.splitlines()]
            for gate, row in parse_gate_statuses("\n".join(lines)).items():
                if gate in GATES and row.status != truth[gate]:
                    return Decision.block("gate_status",
                                          "GATE statuses are set only by phase_gate (the state file shows them)")
        return None

    # --- terminal ----------------------------------------------------------------------------------

    def check_terminal(self, command: str, workdir: Any = None) -> Decision:
        if not command.strip():
            return Decision.allow()
        base = self.repo_root
        if workdir:
            if not self.inside_repo(str(workdir)):
                return Decision.block("workdir_outside_repo", f"workdir {workdir!r} is outside the project repository")
            base = self._host_path(str(workdir)).resolve()
        for pattern in self._deny:
            if pattern.search(command):
                return Decision.block("destructive", f"command matches deny pattern {pattern.pattern!r}")
        if problem := expansion_problem(command):
            if problem == "heredoc":
                return Decision.block("heredoc", "heredocs are not checked; write files with write_file")
            return Decision.block("substitution", f"{problem} cannot be verified; write the value literally")
        if decision := self._check_hosts(_URL_RE.findall(command)):
            return decision
        try:
            tokens = tokenize(command)
        except ValueError:
            return Decision.block("parse", "command cannot be parsed safely")
        bases = [base]
        runners: list[str] = []
        for segment in _split_segments(tokens):
            decision, runner = self._check_segment(segment, bases)
            if decision is not None:
                return decision
            if runner:
                runners.append(runner)
        return self._runner_decision(runners, "+".join(sorted(set(runners)))) if runners else Decision.allow()

    def _runner_decision(self, runners: list[str], key: str) -> Decision:
        problem = self._sandbox_problem()
        if problem is None:
            return Decision.allow()
        return Decision.ask("code_runner", f"{', '.join(sorted(set(runners)))} runs arbitrary code outside a "
                                           f"sandbox ({problem})", key)

    def _check_segment(self, tokens: list[str], bases: list[Path]) -> tuple[Decision | None, str]:
        rest: list[str] = []
        i = 0
        while i < len(tokens):  # redirections may appear anywhere in a simple command
            token = tokens[i]
            if _REDIRECT_OP_RE.match(token):
                target = tokens[i + 1] if i + 1 < len(tokens) else ""
                fd_dup = token.endswith("&") or token.startswith(">&")
                skip = target == "/dev/null" or (fd_dup and (target.isdigit() or target == "-"))
                if not skip and (problem := self._write_target_problem(target, bases)):
                    return Decision.block("write_outside_repo", f"redirect: {problem}"), ""
                i += 2
                continue
            if _INPUT_OP_RE.match(token):
                i += 2
                continue
            rest.append(token)
            i += 1
        while rest and (match := _ENV_ASSIGN_RE.match(rest[0])):
            if _DANGEROUS_ENV_RE.match(match.group(1)):
                return Decision.block("env", f"setting {match.group(1)} changes what the command runs"), ""
            rest.pop(0)
        if not rest:
            return None, ""
        if "/" in rest[0]:
            program = rest[0]
            return None, program  # a script or binary by path runs whatever it contains
        program = rest[0]
        if program not in self.settings.allowed_commands:
            return Decision.block("not_allowlisted", f"{program!r} is not in the command allowlist"), ""
        args = rest[1:]
        if program == "cd":
            if not args or args[0] == "-":
                return Decision.block("cd_outside_repo", "cd without a target leaves the project repository"), ""
            if not all(self.inside_repo(args[0], b) for b in bases):
                return Decision.block("cd_outside_repo", f"cd {args[0]!r} leaves the project repository"), ""
            bases.extend(self._host_path(str(b / args[0])).resolve() for b in list(bases))
            return None, ""
        if program in self.settings.code_runners:
            return self._check_output_options(program, args, bases), program
        if program == "git":
            return self._check_git(args, bases), ""
        if program == "find" and (bad := _FIND_FORBIDDEN.intersection(args)):
            return Decision.block("find_action", f"find {min(bad)} runs or deletes; list files instead"), ""
        if program in _HTTP_CLIENTS:
            return self._check_http_client(_HTTP_CLIENTS[program], args, bases), ""
        if program in _WRITE_COMMANDS:
            for arg in args:
                if not arg.startswith("-") and (problem := self._write_target_problem(arg, bases)):
                    return Decision.block("write_outside_repo", problem), ""
        if program == "uniq":
            positional = [a for a in args if not a.startswith("-")]
            if len(positional) > 1 and (problem := self._write_target_problem(positional[1], bases)):
                return Decision.block("write_outside_repo", problem), ""
        return self._check_output_options(program, args, bases), ""

    def _check_output_options(self, program: str, args: list[str], bases: list[Path]) -> Decision | None:
        names = frozenset(_OUTPUT_OPTIONS.get(program, ()))
        for option, value in _parse_options(args, names) if names else ():
            if option in names and value != "-" and (problem := self._write_target_problem(value, bases)):
                return Decision.block("write_outside_repo", f"{program} output: {problem}")
        return None

    # --- curl / wget -------------------------------------------------------------------------------

    def _check_http_client(self, spec: _HttpClient, args: list[str], bases: list[Path]) -> Decision | None:
        hosts: list[str] = []
        for option, value in _parse_options(args, spec.value_opts):
            if option is None:
                hosts.append(value)  # positional: a URL, with or without scheme
            elif option in spec.forbidden:
                return Decision.block("network", f"{spec.name} {option} can redirect the request; not allowed")
            elif option in spec.output_opts and value != "-" and \
                    (problem := self._write_target_problem(value, bases)):
                return Decision.block("write_outside_repo", f"{spec.name} output: {problem}")
            elif option in spec.host_opts:
                hosts.append(value)
        return self._check_hosts(hosts, bare_hosts=True)

    # --- git ---------------------------------------------------------------------------------------

    def _check_git(self, args: list[str], bases: list[Path]) -> Decision | None:
        args = list(args)
        while args and args[0].startswith("-"):
            option = args.pop(0)
            if option == "-C" and args:
                target = args.pop(0)
                if not all(self.inside_repo(target, b) for b in bases):
                    return Decision.block("git_outside_repo", f"git -C {target!r} is outside the project repository")
            elif option not in _GIT_GLOBAL_FLAGS:
                return Decision.block("git_config", f"git {option} can redirect git outside the policy")
        if not args:
            return None
        sub, rest = args[0], args[1:]
        if sub not in GIT_SUBCOMMANDS:
            return Decision.block("git_subcommand", f"git {sub!r} is not allowed (aliases and plumbing included)")
        if any(a.startswith(_GIT_FORBIDDEN_OPTION_PREFIXES) for a in rest):
            return Decision.block("git_config", f"git {sub} option redirects output or programs")
        if sub == "config" and not _GIT_CONFIG_READ.intersection(rest):
            return Decision.block("git_config", "git config is read-only here (aliases, hooks, ssh command)")
        if sub == "remote" and rest and rest[0] not in {"-v", "--verbose", "show", "get-url"}:
            return Decision.block("git_remote", "changing git remotes is not allowed")
        if sub == "branch" and any(a.startswith(("-u", "--set-upstream", "--track")) for a in rest):
            return Decision.block("git_config", "changing the upstream of a branch is not allowed")
        if sub in _GIT_NETWORK and (decision := self._check_git_remotes(rest)):
            return decision
        if sub in {"clone", "init"}:
            positional = [a for a in rest if not a.startswith("-")]
            dest = positional[-1] if positional and (sub == "init" or len(positional) > 1) else None
            if dest and (problem := self._write_target_problem(dest, bases)):
                return Decision.block("write_outside_repo", f"git {sub}: {problem}")
        if sub == "push":
            return self._check_push(rest)
        return None

    def _check_git_remotes(self, args: list[str]) -> Decision | None:
        """The repository argument (first positional) must be a configured remote or an allowed host."""
        if any(a.startswith("--repo") for a in args):
            return Decision.block("git_remote", "git --repo is not allowed; name a configured remote")
        positional = [a for a in args if not a.startswith("-")]
        if not positional:
            return None
        repo_arg = positional[0]
        if "://" in repo_arg:
            return self._check_hosts([repo_arg])
        if match := _SCP_RE.match(repo_arg):
            return self._check_hosts([match.group(1)])
        return None

    def _check_push(self, args: list[str]) -> Decision | None:
        positional = []
        for arg in args:
            if arg in {"-f", "--force", "--mirror", "--all", "--tags", "--prune", "-d", "--delete", "-u",
                       "--set-upstream"} or arg.startswith(("--force", "--repo", "--delete")) \
                    or (arg.startswith("-") and not arg.startswith("--") and ("f" in arg or "d" in arg)):
                return Decision.block("git_push_force", f"git push {arg} is not allowed")
            if not arg.startswith("-"):
                positional.append(arg)
        if len(positional) < 2:
            return Decision.block("git_push_refspec",
                                  "name the remote and the branch explicitly: git push origin agent-<project>")
        for refspec in positional[1:]:
            if refspec.startswith("+"):
                return Decision.block("git_push_force", "forced refspec (+) is not allowed")
            src, _, dst = refspec.partition(":")
            src = self._branch_reader(self.repo_root) if src in {"", "HEAD"} else src
            target = (dst or src).removeprefix("refs/heads/")
            if target == "HEAD":
                target = self._branch_reader(self.repo_root)
            project = self._agent_project(target)
            if project is None:
                return Decision.block("git_push_branch", f"push is allowed only to agent-<project>, not {target!r}")
            if problem := self._committed_state_problem(project, src):
                return Decision.block("gate_status", problem)
        return None

    def _agent_project(self, branch: str) -> str | None:
        if not branch.startswith("agent-"):
            return None
        project = branch.removeprefix("agent-")
        # A project is under work once phase_gate opened its ledger.
        return project if self._state is not None and self._state().in_progress(project) else None

    def _committed_state_problem(self, project: str, rev: str) -> str | None:
        if self._state is None:
            return "GATE ledger unavailable"
        path = f"agent-state/{project}.md"
        text = self._committed_file(self.repo_root, rev, path)
        if text is None:
            return f"{path} is not committed on {rev}; commit it before pushing"
        if self._state().rendered(project, text) != text:
            return (f"the GATE tracker committed in {path} differs from the GATE ledger; commit the restored "
                    "file (git add agent-state && git commit) before pushing")
        return None

    # --- network -----------------------------------------------------------------------------------

    def host_allowed(self, host: str) -> bool:
        host = host.lower().rstrip(".")
        return any(host == h.lower() or host.endswith("." + h.lower().lstrip(".")) for h in self.settings.allowed_hosts)

    def _check_hosts(self, urls_or_hosts: Iterable[str], *, bare_hosts: bool = False) -> Decision | None:
        for item in urls_or_hosts:
            if "://" in item:
                host = urlparse(item).hostname
            elif bare_hosts:
                host = urlparse("//" + item).hostname  # curl evil.com/x, wget user@host:8080
            else:
                host = item
            if host is None and bare_hosts and item:
                return Decision.block("network", f"cannot tell the host of {item!r}")
            if host and not self.host_allowed(host):
                return Decision.block("network", f"host {host!r} is not in network.allowed_hosts")
        return None

    def _check_url_args(self, args: Mapping[str, Any]) -> Decision | None:
        urls: list[str] = []
        for key in URL_ARG_KEYS:
            value = args.get(key)
            if isinstance(value, str):
                urls.append(value)
            elif isinstance(value, list):
                urls += [str(v) for v in value]
        return self._check_hosts(u for u in urls if "://" in u)
