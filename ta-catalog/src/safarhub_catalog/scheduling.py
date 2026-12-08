from datetime import timedelta


def evaluate_pair(first, second, minutes):
    """Classify all departure combinations for a known trip ordering."""
    if not minutes or not first.start or not first.end or not second.start or not second.end:
        return "INDETERMINATE"
    minimum, maximum = (timedelta(minutes=value) for value in minutes)
    if first.start + minimum > second.end:
        return "INFEASIBLE"
    if first.end + maximum <= second.start:
        return "FEASIBLE"
    return "INDETERMINATE"
