from backend.auth import _authorized_transaction

class ReplayUnavailable(ValueError): pass

def preview(pool,user,tenant,message_id,session):
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        # Existing failed/retry statuses do not prove absence of remote delivery.
        raise ReplayUnavailable("Повторная отправка недоступна: нет подтверждения отсутствия доставки")

def confirm(pool,user,tenant,message_id,session,confirmation,request_key,reason_code):
    with _authorized_transaction(pool,user,tenant,"account.manage") as conn:
        raise ReplayUnavailable("Повторная отправка недоступна: нет подтверждения отсутствия доставки")
