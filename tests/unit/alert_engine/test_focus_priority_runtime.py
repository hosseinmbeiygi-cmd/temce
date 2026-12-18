from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from services.alert_engine.engine import _same_state_events
from services.alert_engine.focus import focus_universe, pack_datasets

NOW=datetime(2026,12,7,8,tzinfo=UTC)
CODE='37281199178613855'


@pytest.mark.asyncio
async def test_universe_uses_exact_text_id_and_both_tenant_parameters():
    s=SimpleNamespace(execute=AsyncMock(side_effect=[
        SimpleNamespace(all=lambda: [('SIDCO',CODE,'stock'),('INACCURATE',37281199178613856,'stock')]),
        SimpleNamespace(all=lambda: [('SIDCO',CODE,'stock')]),
        SimpleNamespace(all=lambda: [(CODE,'SIDCO','IRO1CIDC0001')]),
    ]))
    out=await focus_universe(s,user_id='test-user',tenant_id='test-tenant')
    assert [(x.symbol,x.ins_code) for x in out]==[('SIDCO',CODE)]
    for sent in s.execute.await_args_list[:2]:
        compiled=sent.args[0].compile()
        assert 'test-user' in compiled.params.values() and 'test-tenant' in compiled.params.values()


def test_dataset_does_not_claim_unchanged_snapshot_is_live_or_guess_ml():
    packed=pack_datasets({'coverage':{
        'quote':{'status':'valid','as_of':'2026-12-07T08:40:00Z','provider':'tsetmc'},
        'history':{'status':'valid','as_of':'2026-12-07'},
    }},now=NOW,expires=False)
    assert packed['quote']['state']=='unverified'
    assert packed['daily']['state']=='fresh'
    assert packed['ml']=={'state':'unverified','as_of':None,'source':None}
    assert pack_datasets({'coverage':{'quote':{'status':'valid','as_of':'2026-12-07T07:00:00Z'}}},
                         now=NOW,expires=True)['quote']['state']=='stale'


def test_notifications_include_changed_coverage_and_new_disclosure_despite_same_recommendation():
    before={'disclosures':[{'link':'https://codal.ir/one','published_jalali':'1405/09/10'}],
            'coverage':{'quote':{'status':'valid'}}}
    after={'disclosures':[{'link':'https://codal.ir/two','published_jalali':'1405/09/16'},
                          {'link':'https://codal.ir/one','published_jalali':'1405/09/10'}],
           'coverage':{'quote':{'status':'missing'}}}
    assert [x[0] for x in _same_state_events(before,after)]==['new_disclosure','coverage_changed']
    assert _same_state_events(after,after)==[]

