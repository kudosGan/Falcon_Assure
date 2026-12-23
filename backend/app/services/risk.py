"""Risk scoring.

score            = likelihood x impact                       (1 to 25)
level            = Low 1-4, Medium 5-9, High 10-16, Critical 17-25
cumulative score = sum of residual scores of risks not avoided
maximum possible = 25 x number of risks not avoided
"""

LIKELIHOOD = ["Rare", "Unlikely", "Possible", "Likely", "Highly Probable"]
IMPACT = ["Insignificant", "Minor", "Moderate", "Major", "Severe"]
LEVELS = ["Low", "Medium", "High", "Critical"]
STATUSES = ["unaddressed", "accepted", "avoided", "mitigated"]


def level(score: int) -> str:
    return "Critical" if score >= 17 else "High" if score >= 10 else "Medium" if score >= 5 else "Low"


def decorate(risk: dict) -> dict:
    inherent = risk["likelihood"] * risk["impact"]
    residual = risk["residual_likelihood"] * risk["residual_impact"]
    return risk | {"inherent_score": inherent, "residual_score": residual, "level": level(residual)}


def summary(risks: list[dict]) -> dict:
    live = [decorate(r) for r in risks if r["status"] != "avoided"]
    return {
        "score": sum(r["residual_score"] for r in live),
        "max_score": 25 * len(live),
        "by_level": {name: sum(r["level"] == name for r in live) for name in LEVELS},
        "by_status": {name: sum(r["status"] == name for r in risks) for name in STATUSES},
    }


def matrix(risks: list[dict]) -> list[list[int]]:
    """matrix[likelihood-1][impact-1] = number of risks (residual rating)."""
    grid = [[0] * 5 for _ in range(5)]
    for r in risks:
        if r["status"] != "avoided":
            grid[r["residual_likelihood"] - 1][r["residual_impact"] - 1] += 1
    return grid
