"""The dedicated local lab. No imports from the repository root: observe.py starts without it on the path (PFL-274)."""
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
CONFIG = ROOT / ".scratch/operations/kubeconfig"
NAMESPACE = "ea-research"
CONTEXT = "kind-ea-824c"


@contextmanager
def local_api():
    from kubernetes import config
    with config.new_client_from_config(config_file=str(CONFIG), context=CONTEXT, persist_config=False) as api:
        endpoint = urlparse(api.configuration.host)
        if endpoint.scheme != "https" or endpoint.hostname != "127.0.0.1":
            raise ValueError("Expected the local kind endpoint")
        yield api
