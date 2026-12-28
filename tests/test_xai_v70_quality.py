from app.tools.executor import timeout_for
from app import config

class T:
    timeout=300
class Fast:
    timeout=None

def test_long_tool_not_capped_at_15():
    assert timeout_for(T())==300
    assert timeout_for(Fast())==config.TOOL_TIMEOUT_SECONDS

def test_ready_and_health_version(client):
    r=client.get('/api/ready'); assert r.status_code==200
    d=r.json(); assert d['version']=="7.10" and 'model_chain' in d
    h=client.get('/api/health').json(); assert h['version']=="7.10"
