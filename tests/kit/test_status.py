from flow_tracking._kit.status import status_text


def test_outcome_only_without_calls():
    assert status_text("5 Task entities.") == "5 Task entities."


def test_calls_follow_a_blank_line_and_overflow_is_counted():
    text = status_text("Dry run.", [f"call {i}" for i in range(9)], limit=3)
    assert text == "Dry run.\n\ncall 0\ncall 1\ncall 2\n+6 more"
