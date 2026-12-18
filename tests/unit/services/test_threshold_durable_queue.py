from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from models.alert import AlertModel
from services.alert_engine import notifier
from services.alert_engine.settings import NotificationPrefs
from services.alert_service import AlertService


@pytest.mark.asyncio
async def test_production_threshold_queues_only_selected_opted_in_channels(monkeypatch):
    alert = AlertModel(id="alr_test", user_id="user-a", tenant_id="tenant-a",
                       symbol="TEST", instrument_id="123", enabled=True,
                       alert_type="price_above", condition='{"field":"price","operator":"gte","threshold":100}',
                       channels='["telegram"]', triggered_count=0)
    session=MagicMock()
    session.execute=AsyncMock(return_value=SimpleNamespace(scalars=lambda:SimpleNamespace(all=lambda:[alert])))
    session.flush=AsyncMock()
    session.begin_nested.return_value.__aenter__.return_value=None
    pref=AsyncMock(return_value=NotificationPrefs(telegram_enabled=True,bale_enabled=True))
    enqueue=AsyncMock(return_value="ntf_test")
    monkeypatch.setattr(notifier,"load_delivery_preferences",pref)
    monkeypatch.setattr(notifier,"notify",enqueue)
    service=AlertService(session,queue_threshold_notifications=True)
    service._deliver_by_channel=AsyncMock()
    hits=await service.evaluate_and_trigger("123","TEST","price",110.0,market="stock")
    assert len(hits)==1 and hits[0]["delivered"] is False
    service._deliver_by_channel.assert_not_awaited()
    k=enqueue.await_args.kwargs
    assert (k["user_id"],k["tenant_id"],k["event_type"])==("user-a","tenant-a","threshold_trigger")
    assert k["prefs"].telegram_enabled and not k["prefs"].bale_enabled
    assert k["dedupe_key"]=="threshold:"+session.add.call_args.args[0].id
    assert alert.last_triggered is not None
    assert session.execute.await_args.args[0]._for_update_arg.skip_locked is True
