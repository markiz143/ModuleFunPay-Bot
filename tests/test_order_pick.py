from services import order_pick
from services.order_pick import Candidate


CS = Candidate("AAAA1111", "Counter-Strike 2", {10})
DOTA = Candidate("BBBB2222", "Dota 2", {20})


def test_one_order_is_used_right_away():
    assert order_pick.only([CS]) is CS


def test_several_orders_are_never_guessed():
    assert order_pick.only([CS, DOTA]) is None
    assert order_pick.only([]) is None


def test_unclear_choice_lists_every_order_with_a_ready_command():
    text = order_pick.choices_text([CS, DOTA], "!код")
    assert "номером" in text
    assert "!код #AAAA1111" in text and "!код #BBBB2222" in text and "Dota 2" in text
