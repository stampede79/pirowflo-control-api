def review_input_ready(input_data: dict) -> tuple[bool, str]:
    metrics = input_data["summary_metrics"]

    completed = metrics["completed_workouts"]
    free_count = metrics["free_activities"]
    open_count = metrics["open_workouts"]

    if completed + free_count == 0:
        return False, "No training sessions"

    if open_count > 0:
        return False, "Open planned workouts"

    workouts = input_data.get("workouts", [])

    completed_items = [
        item for item in workouts
        if item.get("status") == "completed"
    ]

    missing = [
        item for item in completed_items
        if item.get("analysis") is None
    ]

    if missing:
        return False, (
            f"{len(missing)} workout analyses missing"
        )

    free_activities = input_data.get(
        "free_activities", []
    )

    missing_free = [
        item for item in free_activities
        if item.get("analysis") is None
    ]

    if missing_free:
        return False, (
            f"{len(missing_free)} free activity analyses missing"
        )

    return True, "Ready"