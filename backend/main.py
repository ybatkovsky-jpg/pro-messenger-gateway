from fastapi import FastAPI
from backend.connectors.telegram_ingress import router

def create_app(webhook_pool=None):
    app=FastAPI(title="PRO Messenger Gateway",version="0.1.0")
    app.state.webhook_pool=webhook_pool
    app.include_router(router)
    @app.get("/health")
    def health() -> dict[str,str]:
        return {"status":"ok"}
    return app

app=create_app()
