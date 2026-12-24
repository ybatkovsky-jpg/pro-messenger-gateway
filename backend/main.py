from fastapi import FastAPI
from backend.connectors.telegram_ingress import router

from backend.connectors.bitrix import router as bitrix_router

from backend.connectors.bitrix_replies import router as reply_router

from backend.connectors.bitrix_lifecycle import router as lifecycle_router

def create_app(webhook_pool=None,bitrix_config=None,bitrix_reply_config=None,bitrix_uninstall_config=None,browser_config=None,telegram_setup_config=None,max_webhook_pool=None):
    app=FastAPI(title="PRO Messenger Gateway",version="0.1.0")
    if browser_config is not None:
        from urllib.parse import urlsplit
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        origin=urlsplit(browser_config[2])
        if origin.scheme!='https' or not origin.hostname or origin.username or origin.password or origin.path or origin.query or origin.fragment:
            raise ValueError('invalid browser origin')
        app.add_middleware(TrustedHostMiddleware,allowed_hosts=[origin.hostname],www_redirect=False)
        from backend.browser_ui import router as browser_router
        app.state.browser_config=browser_config
        app.include_router(browser_router)
    app.state.telegram_setup_config=telegram_setup_config
    app.state.webhook_pool=webhook_pool
    app.include_router(router)
    from backend.connectors.max_ingress import router as max_router
    app.state.max_webhook_pool=max_webhook_pool
    app.include_router(max_router)
    app.state.bitrix_config=bitrix_config
    app.include_router(bitrix_router)
    app.state.bitrix_reply_config=bitrix_reply_config
    app.include_router(reply_router)
    app.state.bitrix_uninstall_config=bitrix_uninstall_config
    app.include_router(lifecycle_router)
    @app.get("/health")
    def health() -> dict[str,str]:
        return {"status":"ok"}
    return app

app=create_app()
