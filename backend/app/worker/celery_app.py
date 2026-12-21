from celery import Celery

from app.core.config import get_settings


def create_celery_app() -> Celery:
    settings = get_settings()
    broker = settings.effective_celery_broker_url or "redis://localhost:6379/0"
    backend = settings.effective_celery_result_backend or broker

    celery = Celery(
        "documind_worker",
        broker=broker,
        backend=backend,
    )
    celery.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        task_track_started=True,
        task_acks_late=True,
        worker_prefetch_multiplier=1,
    )
    return celery


celery_app = create_celery_app()


@celery_app.task(name="documind.health.ping")
def worker_ping() -> dict[str, str]:
    """Minimal M1 connectivity task verifying Celery broker/worker execution."""
    return {"status": "ok"}
