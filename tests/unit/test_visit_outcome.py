from app.services.visits import effective_outcome


def test_a_checkout_wins_over_everything():
    assert effective_outcome({"outcome": "will_think"}, True, True) == "bought_or_reserved"


def test_the_recorded_outcome_is_used_when_there_is_no_checkout():
    assert effective_outcome({"outcome": "will_think"}, False, True) == "will_think"
    assert effective_outcome({"outcome": "left_without_buying"}, False, False) == "left_without_buying"


def test_a_rep_call_alone_means_handed_to_a_rep():
    assert effective_outcome(None, False, True) == "handed_to_rep"


def test_nothing_known_stays_empty():
    assert effective_outcome(None, False, False) is None
    assert effective_outcome({}, False, False) is None


def test_summary_text_loses_markdown_stars_and_the_lead_in():
    from app.services.analytics import tidy_summary

    raw = "Here is the summary:\n\n*   **Wanted:** a fridge\n* **Next:** call back"
    assert tidy_summary(raw) == "• Wanted: a fridge\n• Next: call back"
