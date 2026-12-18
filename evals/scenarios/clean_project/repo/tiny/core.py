"""Tiny service: summary statistics over a list of numbers."""

from statistics import mean


def summarize(values: list[float]) -> dict[str, float]:
    return {"count": float(len(values)), "mean": mean(values) if values else 0.0}


if __name__ == "__main__":
    assert summarize([1.0, 3.0]) == {"count": 2.0, "mean": 2.0}
    print("ok")
