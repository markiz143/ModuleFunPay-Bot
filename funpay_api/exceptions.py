class FunPayError(Exception):
    pass


class AuthenticationError(FunPayError):
    pass


class RequestError(FunPayError):
    pass


class OfferSlotLimitError(RequestError):
    pass


class RequestCancelled(RequestError):
    pass


class AccountBannedError(FunPayError):
    pass


class ProxyError(FunPayError):
    pass
