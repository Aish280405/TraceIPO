from app.worker.celery_app import celery_app


@celery_app.task(name="system.ping")
def ping() -> str:
    """Round-trip check used by smoke tests. Pipeline tasks (OCR, extraction, ...) arrive in later phases."""
    return "pong"
