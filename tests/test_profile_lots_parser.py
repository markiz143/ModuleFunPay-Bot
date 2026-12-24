from pathlib import Path

import pytest

from funpay_api.account import (
    _parse_profile_lots_bs4,
    _parse_profile_lots_lxml,
    parse_profile_lots,
)

OFFER = """
<a href="https://funpay.com/lots/offer?id={lot_id}" class="tc-item{extra_class}">
  <div class="tc-desc"><div class="tc-desc-text">{title}</div></div>
  <div class="tc-price" {data_s}><div>{text_price} <span class="unit">{unit}</span></div></div>
  {overlay}
</a>"""

PAGE = """<!DOCTYPE html><html><body>
<div class="offer">
  <div class="offer-list-title"><h3><a href="https://funpay.com/lots/3789/">ChatGPT</a></h3></div>
  <div class="tc">{first}</div>
</div>
<div class="offer">
  <div class="offer-list-title"><h3><a href="https://funpay.com/chips/12/">Chips</a></h3></div>
  <div class="tc">{second}</div>
</div>
<a href="/users/1/" class="not-an-offer">profile</a>
</body></html>"""


def _offer(lot_id, *, title="Game &amp; DLC 💠", price="150.5", unit="₽",
           inactive=False, overlay=False, text_only=False):
    return OFFER.format(
        lot_id=lot_id,
        extra_class=" tc-item-inactive" if inactive else "",
        title=title,
        data_s="" if text_only else f'data-s="{price}"',
        text_price="1 234,50" if text_only else price,
        unit=unit,
        overlay='<div class="tc-overlay"></div>' if overlay else "",
    )


def _page():
    first = "".join([
        _offer(1),
        _offer(2, inactive=True),
        _offer(3, overlay=True),
        _offer(4, text_only=True, unit="$"),
        _offer(5, unit="EUR"),
    ] + [_offer(100 + i) for i in range(300)])
    second = _offer(9, title="  spaced  ")
    return PAGE.format(first=first, second=second)


def test_fast_parser_matches_reference_on_edge_cases():
    html = _page()
    expected = _parse_profile_lots_bs4(html)

    assert _parse_profile_lots_lxml(html) == expected
    by_id = {lot["lot_id"]: lot for lot in expected}
    assert by_id[1]["node_id"] == 3789 and by_id[1]["price"] == 150.5
    assert by_id[2]["active"] is False and by_id[3]["active"] is False
    assert by_id[4]["price"] == 1234.5 and by_id[4]["currency"] == "$"
    assert by_id[5]["currency"] == "€"
    assert by_id[9]["node_id"] is None and by_id[9]["description"] == "spaced"


def test_fast_parser_matches_reference_on_saved_funpay_profile():
    saved = Path(__file__).resolve().parents[1] / "debug_profile.html"
    if not saved.exists():
        pytest.skip("saved FunPay profile page is not available")
    html = saved.read_text(encoding="utf-8", errors="ignore")

    assert _parse_profile_lots_lxml(html) == _parse_profile_lots_bs4(html)


def test_parser_falls_back_to_reference_when_fast_path_fails(monkeypatch):
    from funpay_api import account

    def broken(_html):
        raise ValueError("unexpected markup")

    monkeypatch.setattr(account, "_parse_profile_lots_lxml", broken)
    html = _page()
    assert parse_profile_lots(html) == _parse_profile_lots_bs4(html)
