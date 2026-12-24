from types import SimpleNamespace

from funpay_api.account import Account

ORDER_PAGE = """
<html><body><div class="content-orders content-orders-order" id="content">
  <div class="param-item"><h5>Краткое описание</h5><div>🌸 【 MECCHA CHAMELEON 】🌸 【 ОФФЛАЙН 】</div></div>
  <div class="param-item"><h5>Подробное описание</h5><div>ОФЛАЙН АККАУНТ MECCHA CHAMELEON</div></div>
  <div class="param-item"><h5>Категория</h5><div><a href="https://funpay.com/lots/4353/">Аккаунты</a></div></div>
  <div class="param-item"><h5>Сумма</h5><div><span>1.24</span> <strong>RUB</strong></div></div>
  <div class="chat chat-float">
    <div class="chat-header"><div class="media-user-name"><a href="https://funpay.com/users/555/">buyer</a></div></div>
    <div class="chat-message-container"><div class="chat-message-list">
      <div class="chat-msg-item" id="message-1"><div class="chat-message"><div class="chat-msg-body">
        <div class="chat-msg-text">ПЕРЕЙТИ К ОПЛАТЕ
          <a href="https://funpay.com/lots/offer?id=10000001">https://funpay.com/lots/offer?id=10000001</a>
          <a href="https://funpay.com/lots/1234/">другая категория</a>
          <img src="https://sfunpay.com/s/chat/aa/bb/photo.jpg">
        </div></div></div></div>
    </div></div>
  </div>
</div></body></html>
"""


def _account(html):
    account = Account.__new__(Account)
    account.id = 777
    account.method = lambda *args, **kwargs: SimpleNamespace(content=html.encode(), status_code=200)  # type: ignore[method-assign]
    return account


def test_lot_link_in_chat_is_not_the_bought_lot():
    details = _account(ORDER_PAGE).get_order_details("AAAA1111")
    assert details["lot_id"] is None
    assert details["lot_url"] == ""
    assert details["node_id"] == 4353
    assert details["lot_name"].startswith("🌸 【 MECCHA CHAMELEON")


def test_lot_link_of_the_order_itself_is_still_used():
    page = ORDER_PAGE.replace(
        "<div>🌸 【 MECCHA CHAMELEON 】🌸 【 ОФФЛАЙН 】</div>",
        '<div><a href="https://funpay.com/lots/offer?id=10000002">🌸 【 MECCHA CHAMELEON 】</a></div>')
    details = _account(page).get_order_details("AAAA1111")
    assert details["lot_id"] == 10000002
    assert details["lot_url"].endswith("id=10000002")
