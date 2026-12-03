from unittest.mock import Mock

import httpx
import pytest
from contracts.models import FileRef
from worker.files import FileFetchError, fetch_all, fetch_uploaded_file


@pytest.fixture
def download_client(monkeypatch):
    def configure(handler):
        client_type = httpx.AsyncClient
        requests = Mock(side_effect=handler)
        transport = httpx.MockTransport(requests)

        def make_client(**kwargs):
            return client_type(transport=transport, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", make_client)
        return requests

    return configure


def file_ref(name):
    return FileRef(
        file_name=name,
        mime_type="text/plain",
        url=f"https://storage.example.org/{name}",
        storage_key=f"map/seed/{name}",
    )


@pytest.mark.asyncio
async def test_signed_file_fetch_preserves_bytes_and_source_metadata(download_client):
    ref = file_ref("notes.txt")
    requests = download_client(lambda request: httpx.Response(200, content=b"Seed notes"))

    result = await fetch_uploaded_file(ref, timeout_s=2)

    assert (result.file_name, result.mime_type, result.storage_key, result.data) == (
        ref.file_name,
        ref.mime_type,
        ref.storage_key,
        b"Seed notes",
    )
    request = requests.call_args.args[0]
    assert request.method == "GET"
    assert str(request.url) == ref.url
    assert request.extensions["timeout"]["read"] == 2


@pytest.mark.asyncio
async def test_batch_download_keeps_successes_in_order_after_a_failed_file(download_client):
    def respond(request):
        if request.url.path == "/expired.txt":
            return httpx.Response(403)
        return httpx.Response(200, content=request.url.path.encode())

    download_client(respond)
    refs = [file_ref("first.txt"), file_ref("expired.txt"), file_ref("last.txt")]

    downloaded, rejections = await fetch_all(refs)

    assert [file.file_name for file in downloaded] == ["first.txt", "last.txt"]
    assert [file.data for file in downloaded] == [b"/first.txt", b"/last.txt"]
    assert len(rejections) == 1
    name, reason = rejections[0]
    assert name == "expired.txt"
    assert "403" in reason


@pytest.mark.asyncio
async def test_network_timeout_surfaces_the_failed_file_name(download_client):
    def time_out(request):
        raise httpx.ReadTimeout("Read timed out", request=request)

    download_client(time_out)

    with pytest.raises(FileFetchError, match="notes.txt") as error:
        await fetch_uploaded_file(file_ref("notes.txt"))
    assert isinstance(error.value.__cause__, httpx.ReadTimeout)
