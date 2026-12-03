"""Unit tests targeting uncovered lines in db/connection.py, db/repository.py, app/core/, and app/main.py."""

from __future__ import annotations

import builtins
import importlib
import json
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import asyncpg
import core.config as config_mod
import core.supabase as supa_mod
import jwt as pyjwt
import main as main_mod
import pytest
from fastapi import FastAPI, HTTPException, Response

from db.connection import create_db_pool
from db.models import EdgeRecord, EmbeddingRecord, EmbeddingSource, JobStatus, JobType, NodeRecord, SeedAssetType
from db.repository import (
    ActiveJobAlreadyExists,
    check_and_bump_map_version,
    create_generation_job,
    create_map_snapshot,
    get_chat_messages,
    get_chat_thread_summary,
    get_job,
    get_latest_job,
    get_map_embeddings,
    get_map_graph,
    get_map_version,
    get_mind_map,
    get_or_create_chat_thread,
    get_recent_chat_messages,
    hybrid_retrieve,
    insert_chat_message,
    insert_embedding,
    insert_embeddings,
    insert_seed_asset,
    list_mind_maps,
    lock_map_for_mutation,
    mark_job_completed,
    mark_job_failed,
    mark_job_rejected,
    mark_job_running,
    mark_seed_asset_extracted,
    persist_generated_graph,
    replace_node_branch,
    restore_map_snapshot,
    search_maps,
    update_chat_thread_summary,
    update_job_progress,
    update_job_status,
    update_map_edge,
    update_map_node,
    update_mind_map_occ,
)


def _make_mock_conn():
    conn = MagicMock()
    conn.fetchval = AsyncMock()
    conn.fetchrow = AsyncMock()
    conn.fetch = AsyncMock()
    conn.execute = AsyncMock()
    conn.executemany = AsyncMock()
    return conn


# ---------------------------------------------------------------------------
# 1. db/connection.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_db_connection_create_db_pool(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        await create_db_pool(dsn=None)

    captured_init = {}

    async def fake_create_pool(**kwargs):
        captured_init["fn"] = kwargs["init"]
        return "pool_obj"

    with patch("db.connection.asyncpg.create_pool", side_effect=fake_create_pool):
        res = await create_db_pool(dsn="postgresql://u:p@localhost/db")
        assert res == "pool_obj"

    # Exercise _init_connection: first schema fails, second succeeds, jsonb encoder/decoder called
    fake_conn = MagicMock()
    codecs = []

    async def fake_set_type_codec(name, encoder, decoder, schema, format):
        if name == "vector" and schema == "extensions":
            raise RuntimeError("not in extensions")
        codecs.append((name, schema, encoder, decoder))

    fake_conn.set_type_codec = fake_set_type_codec
    await captured_init["fn"](fake_conn)
    assert len(codecs) == 2
    vec_enc, vec_dec = codecs[0][2], codecs[0][3]
    assert vec_enc([1, 2]) == "[1.0,2.0]"
    assert vec_dec("[1.0,2.0]") == [1.0, 2.0]
    jb_enc, jb_dec = codecs[1][2], codecs[1][3]
    assert jb_enc('{"a":1}') == '{"a":1}'
    assert jb_enc({"a": 1}) == '{"a": 1}'
    assert jb_dec('{"a":1}') == {"a": 1}


# ---------------------------------------------------------------------------
# 2. db/repository.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_repository_maps_chat_and_jobs():
    conn = _make_mock_conn()
    uid, mid, jid, tid = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)

    # list_mind_maps, get_mind_map
    conn.fetch.return_value = [{"id": mid, "title": "M"}]
    assert len(await list_mind_maps(conn, uid)) == 1
    conn.fetchrow.return_value = {"id": mid, "title": "M"}
    assert (await get_mind_map(conn, mid))["id"] == mid  # type: ignore[index]
    conn.fetchrow.return_value = None
    assert await get_mind_map(conn, mid) is None

    # search_maps with offset > 0
    conn.fetch.return_value = []
    assert await search_maps(conn, uid, "term", offset=5) == []

    # update_mind_map_occ: expected_updated_at NOT_FOUND; no expected_updated_at success & NOT_FOUND
    conn.fetchrow.return_value = None
    conn.fetchval.return_value = None
    assert await update_mind_map_occ(conn, map_id=mid, user_id=uid, expected_updated_at=now) == (None, "NOT_FOUND")
    conn.fetchrow.return_value = {"id": mid, "title": "New"}
    row, status = await update_mind_map_occ(conn, map_id=mid, user_id=uid, expected_updated_at=None, title="New")
    assert row is not None and status is None
    conn.fetchrow.return_value = None
    assert await update_mind_map_occ(conn, map_id=mid, user_id=uid, expected_updated_at=None) == (None, "NOT_FOUND")

    # get_or_create_chat_thread: insert returns row; insert returns None & second select returns None -> RuntimeError
    conn.fetchrow.side_effect = [None, {"id": tid}]
    assert await get_or_create_chat_thread(conn, mid, uid) == tid
    conn.fetchrow.side_effect = [None, None, None]
    with pytest.raises(RuntimeError, match="disappeared"):
        await get_or_create_chat_thread(conn, mid, uid)
    conn.fetchrow.side_effect = None

    # insert_chat_message with JSON strings (valid + invalid)
    conn.fetchrow.return_value = {"id": uuid4()}
    await insert_chat_message(
        conn,
        tid,
        "assistant",
        "hi",
        proposed_action='{"a": 1}',  # type: ignore[arg-type]
        metadata="bad-json",  # type: ignore[arg-type]
    )
    await insert_chat_message(
        conn,
        tid,
        "assistant",
        "hi",
        proposed_action="bad-json",  # type: ignore[arg-type]
        metadata='{"b": 2}',  # type: ignore[arg-type]
    )

    # get_chat_messages: invalid JSON, dismissed, confirmed, pending, plain
    conn.fetch.return_value = [
        {
            "id": uuid4(),
            "role": "user",
            "content": "1",
            "proposed_action": "bad",
            "metadata": "bad",
            "is_confirmed": True,
        },
        {
            "id": uuid4(),
            "role": "assistant",
            "content": "2",
            "proposed_action": '{"a":1}',
            "metadata": '{"execution_status":"dismissed"}',
            "is_confirmed": False,
        },
        {
            "id": uuid4(),
            "role": "assistant",
            "content": "3",
            "proposed_action": {"a": 1},
            "metadata": {},
            "is_confirmed": True,
        },
        {
            "id": uuid4(),
            "role": "assistant",
            "content": "4",
            "proposed_action": {"a": 1},
            "metadata": {},
            "is_confirmed": None,
        },
    ]
    msgs = await get_chat_messages(conn, mid)
    assert len(msgs) == 4 and msgs[0]["proposed_action"] is None and msgs[1]["is_confirmed"] is False

    # get_chat_thread_summary: missing row, KeyError fallback
    conn.fetchrow.return_value = None
    assert await get_chat_thread_summary(conn, mid) is None

    class _BadRow:
        def __getitem__(self, k):
            raise KeyError(k)

    conn.fetchrow.return_value = _BadRow()
    assert await get_chat_thread_summary(conn, mid) is None

    # update_chat_thread_summary & get_recent_chat_messages
    await update_chat_thread_summary(conn, mid, "sum", summary_through_message_id=uuid4())
    await update_chat_thread_summary(conn, mid, "sum")
    conn.fetch.return_value = [{"id": uuid4(), "content": "c1"}, {"id": uuid4(), "content": "c2"}]
    rec = await get_recent_chat_messages(conn, mid)
    assert len(rec) == 2

    # create_generation_job UniqueViolationError branches
    conn.fetchrow.side_effect = asyncpg.UniqueViolationError("uq_generation_jobs_active_full_map")
    with pytest.raises(ActiveJobAlreadyExists):
        await create_generation_job(conn, map_id=mid, job_type=JobType.GENERATE)
    conn.fetchrow.side_effect = asyncpg.UniqueViolationError("other_constraint")
    with pytest.raises(asyncpg.UniqueViolationError):
        await create_generation_job(conn, map_id=mid, job_type=JobType.GENERATE)
    conn.fetchrow.side_effect = None

    # update_job_status & mark_job_* & get_latest_job & get_job
    await update_job_status(conn, job_id=jid, status=JobStatus.RUNNING, progress_percent=10, error_message=None)
    await update_job_status(conn, job_id=jid, status=JobStatus.COMPLETED, progress_percent=100, error_message="done")
    await mark_job_running(conn, jid)
    await update_job_progress(conn, jid, 50)
    await mark_job_completed(conn, jid)
    await mark_job_failed(conn, jid, "err")
    await mark_job_rejected(conn, jid, "rej")

    conn.fetchrow.return_value = None
    assert await get_latest_job(conn, mid) is None
    assert await get_job(conn, mid, jid) is None
    conn.fetchrow.return_value = {"id": jid, "error_message": "e" * 600}
    assert len((await get_latest_job(conn, mid))["error_message"]) == 500  # type: ignore[index]
    assert len((await get_job(conn, mid, jid))["error_message"]) == 500  # type: ignore[index]


@pytest.mark.asyncio
async def test_repository_graph_embeddings_snapshots_and_locking():
    conn = _make_mock_conn()
    mid, jid, nid, eid, sid = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()

    # persist_generated_graph & get_map_graph
    n_rec = NodeRecord(id=nid, map_id=mid, label="Root", description=None, node_type="root")
    e_rec = EdgeRecord(id=eid, map_id=mid, source_node_id=nid, target_node_id=nid, label="self")
    await persist_generated_graph(conn, map_id=mid, source_job_id=jid, nodes=[n_rec], edges=[e_rec])
    assert conn.executemany.await_count == 2
    conn.fetch.side_effect = [[{"id": nid}], [{"id": eid}]]
    g = await get_map_graph(conn, mid)
    assert len(g["nodes"]) == 1 and len(g["edges"]) == 1
    conn.fetch.side_effect = None

    # seed assets & embeddings & hybrid_retrieve
    conn.fetchrow.return_value = {
        "id": uuid4(),
        "generation_job_id": jid,
        "asset_type": "text",
        "file_name": None,
        "storage_key": None,
        "mime_type": None,
        "content_text": "hello",
        "file_size_bytes": 5,
        "checksum_sha256": None,
    }
    sa = await insert_seed_asset(
        conn,
        generation_job_id=jid,
        asset_type=SeedAssetType.TEXT,
        file_name=None,
        storage_key=None,
        mime_type=None,
        content_text="hello",
        file_size_bytes=5,
        checksum_sha256=None,
    )
    assert sa.asset_type == SeedAssetType.TEXT

    await insert_embeddings(conn, [])
    emb = EmbeddingRecord(
        id=None,
        generation_job_id=jid,
        map_id=mid,
        chunk_text="chunk",
        pinecone_vector_id="v1",
        embedding_model="text-3",
        source=EmbeddingSource.UPLOADED_SEED,
    )
    await insert_embeddings(conn, [emb])
    conn.fetchrow.return_value = {"id": uuid4()}
    await insert_embedding(
        conn,
        generation_job_id=jid,
        map_id=mid,
        chunk_text="chunk",
        embedding_model="text-3",
        source=EmbeddingSource.UPLOADED_SEED,
    )
    await mark_seed_asset_extracted(conn, uuid4(), "extracted")

    conn.fetch.return_value = [
        {
            "id": uuid4(),
            "generation_job_id": jid,
            "map_id": mid,
            "chunk_text": "c",
            "pinecone_vector_id": "v1",
            "embedding_model": "m",
            "source": "uploaded_seed",
            "source_title": None,
            "source_url": None,
        }
    ]
    assert len(await get_map_embeddings(conn, mid)) == 1
    with pytest.raises(NotImplementedError):
        await hybrid_retrieve(conn, map_id=mid, query_embedding=[0.1], query_text="q", top_k=3)

    # get_map_version & lock_map_for_mutation & check_and_bump_map_version
    conn.fetchval.return_value = 3
    assert await get_map_version(conn, mid) == 3

    class _RowNoGet:
        def __init__(self, ver):
            self.version = ver

        def __getitem__(self, k):
            raise KeyError(k)

    conn_lock = MagicMock()
    conn_lock.fetchval = AsyncMock(return_value=None)
    conn_lock.fetchrow = AsyncMock(return_value=_RowNoGet("bad-int"))
    assert await lock_map_for_mutation(conn_lock, mid) == 1

    conn_lock.fetchrow = AsyncMock(return_value=None)
    with pytest.raises(ValueError, match="Map not found"):
        await lock_map_for_mutation(conn_lock, mid)

    conn_lock_no_row = MagicMock()
    conn_lock_no_row.fetchval = AsyncMock(return_value=None)
    conn_lock_no_row.fetchrow = None
    with pytest.raises(ValueError, match="Map not found"):
        await lock_map_for_mutation(conn_lock_no_row, mid)

    # Sync non-coroutine fetchval/fetchrow returning None -> falls through to return 1 (line 921)
    conn_lock_sync = SimpleNamespace(fetchval=lambda *a: None, fetchrow=lambda *a: None)
    assert await lock_map_for_mutation(conn_lock_sync, mid) == 1  # type: ignore[arg-type]

    conn.fetchval.side_effect = [None, None]
    with pytest.raises(ValueError, match="Map not found"):
        await check_and_bump_map_version(conn, mid, expected_version=1)
    conn.fetchval.side_effect = [None]
    with pytest.raises(ValueError, match="Map not found"):
        await check_and_bump_map_version(conn, mid, expected_version=None)
    conn.fetchval.side_effect = None

    # update_map_node & update_map_edge empty/unallowed updates
    conn.fetchrow.return_value = {"id": nid}
    await update_map_node(conn, mid, nid, {})
    await update_map_node(conn, mid, nid, {"not_allowed": 1})
    await update_map_edge(conn, mid, eid, {})
    await update_map_edge(conn, mid, eid, {"edge_data": {"k": 1}})
    await update_map_edge(conn, mid, eid, {"not_allowed": 1})

    # create_map_snapshot None -> RuntimeError
    conn.fetch.return_value = []
    conn.fetchval.return_value = None
    with pytest.raises(RuntimeError, match="INSERT returned no ID"):
        await create_map_snapshot(conn, map_id=mid)

    # restore_map_snapshot: not found -> ValueError; full restore with snapshot_data + deleted/updated/created edges
    conn.fetchval.return_value = 1
    conn.fetchrow.return_value = None
    with pytest.raises(ValueError, match="Snapshot"):
        await restore_map_snapshot(conn, map_id=mid, snapshot_id=sid)

    n_snap, e_keep, e_new, e_del = uuid4(), uuid4(), uuid4(), uuid4()
    conn.fetchval.side_effect = [1, sid, 2]  # lock, safety snap, bump version
    conn.fetchrow.side_effect = [
        {
            "id": sid,
            "nodes_snapshot": None,
            "edges_snapshot": None,
            "snapshot_data": {
                "nodes": [{"id": str(n_snap), "label": "S"}],
                "edges": [
                    {"id": str(e_keep), "source_node_id": str(n_snap), "target_node_id": str(n_snap)},
                    {"id": str(e_new), "source_node_id": str(n_snap), "target_node_id": str(n_snap)},
                ],
            },
        },
        {"id": n_snap},  # create_map_node
        {"id": e_keep},  # update_map_edge
        {"id": e_new},  # create_map_edge
    ]
    conn.fetch.side_effect = [
        [],
        [],  # safety snapshot list_map_nodes/edges
        [],  # existing_node_rows
        [{"id": e_keep}, {"id": e_del}],  # existing_edge_rows
    ]
    restored = await restore_map_snapshot(conn, map_id=mid, snapshot_id=sid)
    assert restored["status"] == "restored"
    conn.fetchval.side_effect = None
    conn.fetchrow.side_effect = None
    conn.fetch.side_effect = None

    # restore_map_snapshot with string JSON nodes_snapshot/edges_snapshot
    conn.fetchval.side_effect = [1, sid, 2]
    conn.fetchrow.side_effect = [
        {"id": sid, "nodes_snapshot": json.dumps([]), "edges_snapshot": json.dumps([])},
    ]
    conn.fetch.side_effect = [[], [], [], []]
    restored2 = await restore_map_snapshot(conn, map_id=mid, snapshot_id=sid)
    assert restored2["nodes_restored"] == 0
    conn.fetchval.side_effect = None
    conn.fetchrow.side_effect = None
    conn.fetch.side_effect = None

    # replace_node_branch: _norm_uuid invalid UUID + string UUID + invalid edge endpoints skipped
    conn.fetchval.return_value = 1
    conn.fetch.side_effect = [
        [{"source_node_id": "bad", "target_node_id": None}],  # list_map_edges
        [],  # existing_collision_rows
    ]
    await replace_node_branch(
        conn,
        map_id=mid,
        target_node_id=nid,
        source_job_id=jid,
        new_nodes=[{"id": "not-uuid", "label": "X"}, {"id": str(uuid4()), "label": "Valid"}],  # type: ignore[list-item]
        new_edges=[{"source_node_id": "bad", "target_node_id": str(nid)}],  # type: ignore[list-item]
    )


# ---------------------------------------------------------------------------
# 3. app/core/config.py & app/core/supabase.py
# ---------------------------------------------------------------------------


def test_core_config_and_supabase_edges(monkeypatch):
    # core/config.py ImportError fallback for dotenv
    orig_import = builtins.__import__

    def block_dotenv(name, *args, **kwargs):
        if name == "dotenv":
            raise ImportError("no dotenv")
        return orig_import(name, *args, **kwargs)

    try:
        with patch("builtins.__import__", side_effect=block_dotenv):
            importlib.reload(config_mod)
    finally:
        importlib.reload(config_mod)

    # core/supabase.py uncovered branches
    with (
        patch.object(supa_mod, "SUPABASE_URL", ""),
        patch.object(supa_mod, "SERVICE_KEY", ""),
        patch.object(supa_mod, "_admin_client", None),
    ):
        assert supa_mod.is_supabase_configured() is False
        with pytest.raises(RuntimeError, match="Supabase admin credentials missing"):
            supa_mod.get_admin_client()
        with pytest.raises(HTTPException) as exc_500:
            supa_mod.anon_client()
        assert exc_500.value.status_code == 500

    with (
        patch.object(supa_mod, "SUPABASE_URL", "https://x.supabase.co"),
        patch.object(supa_mod, "ANON_KEY", "anon-key"),
        patch("core.supabase.create_client", return_value="anon_cli"),
    ):
        assert supa_mod.anon_client() == "anon_cli"

    # _evict_expired_or_oldest
    test_cache = {"expired": (0.0, "v1"), "oldest": (time.monotonic() + 100, "v2")}
    supa_mod._evict_expired_or_oldest(test_cache, max_size=2)
    assert "expired" not in test_cache

    test_cache2 = {"k1": (time.monotonic() + 100, "v1"), "k2": (time.monotonic() + 100, "v2")}
    supa_mod._evict_expired_or_oldest(test_cache2, max_size=2)
    assert "k1" not in test_cache2 and "k2" in test_cache2

    # clear_profile_cache & clear_token_cache
    supa_mod._PROFILE_CACHE[(1, "u1")] = (time.monotonic() + 10, {"role": "user", "suspended_at": None})
    supa_mod.clear_profile_cache("u1")
    assert (1, "u1") not in supa_mod._PROFILE_CACHE
    supa_mod._PROFILE_CACHE[(1, "u2")] = (time.monotonic() + 10, {"role": "user", "suspended_at": None})
    supa_mod.clear_profile_cache()
    assert supa_mod._PROFILE_CACHE == {}

    supa_mod._TOKEN_CACHE[(1, "dig")] = (time.monotonic() + 10, None, SimpleNamespace(id="u-clear"))
    supa_mod.clear_token_cache(user_id="u-clear")
    assert supa_mod._TOKEN_CACHE == {}

    # _unverified_jwt_exp bad payload
    assert supa_mod._unverified_jwt_exp("a.!!!.c") is None

    # _try_local_jwt_verify RS256 JWKS, unknown alg -> None, generic Exception -> None
    hmac_secret = "s" * 48
    jwks_tok = pyjwt.encode(
        {"sub": "u1", "role": "authenticated", "exp": int(time.time()) + 60, "aud": "authenticated"},
        hmac_secret,
        algorithm="HS256",
    )
    # Test unknown alg
    unk_tok = pyjwt.encode(
        {"sub": "u1", "role": "authenticated", "exp": int(time.time()) + 60}, hmac_secret, algorithm="HS384"
    )
    with patch.object(supa_mod, "anon_client", supa_mod._REAL_ANON_CLIENT_FN):
        assert supa_mod._try_local_jwt_verify(unk_tok) is None

        # RS256 JWKS path
        with (
            patch.object(supa_mod, "SUPABASE_URL", "https://jwks.supabase.co"),
            patch("core.supabase.pyjwt.get_unverified_header", return_value={"alg": "RS256"}),
            patch("core.supabase.pyjwt.PyJWKClient") as mock_jwk_cls,
            patch("core.supabase.pyjwt.decode", return_value={"sub": "u1", "role": "authenticated"}),
        ):
            mock_jwk_cls.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(key="pub")
            supa_mod._JWKS_CLIENTS.clear()
            u_rs = supa_mod._try_local_jwt_verify(jwks_tok)
            assert u_rs is not None and u_rs.id == "u1"

        # Generic decode error -> None
        with (
            patch.object(supa_mod, "SUPABASE_URL", "https://jwks.supabase.co"),
            patch("core.supabase.pyjwt.get_unverified_header", side_effect=RuntimeError("hdr err")),
        ):
            assert supa_mod._try_local_jwt_verify(jwks_tok) is None

    # verify_access_token expired cache eviction + TTL clamped to remaining JWT exp
    supa_mod._TOKEN_CACHE.clear()
    short_tok = pyjwt.encode({"sub": "u1", "exp": int(time.time()) + 5}, hmac_secret, algorithm="HS256")
    fake_anon = MagicMock()
    fake_anon.auth.get_user.return_value = SimpleNamespace(user=SimpleNamespace(id="u1"))
    with patch.object(supa_mod, "anon_client", return_value=fake_anon):
        ck = (id(supa_mod.anon_client), __import__("hashlib").sha256(short_tok.encode()).hexdigest())
        supa_mod._TOKEN_CACHE[ck] = (0.0, None, SimpleNamespace(id="stale"))
        u_ver = supa_mod.verify_access_token(short_tok)
        assert u_ver.id == "u1"

    # require_active_profile: cached suspended (403), len != 1 (503), malformed profile (503)
    supa_mod._PROFILE_CACHE[(id(supa_mod.admin), "u-susp")] = (
        time.monotonic() + 60,
        {"role": "user", "suspended_at": "2026-01-01"},
    )
    with pytest.raises(HTTPException) as exc_403:
        supa_mod.require_active_profile("u-susp")
    assert exc_403.value.status_code == 403

    fake_adm = MagicMock()
    fake_adm.table.return_value.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(
        data=[{"a": 1}, {"a": 2}]
    )
    with patch.object(supa_mod, "admin", fake_adm):
        with pytest.raises(HTTPException) as exc_503a:
            supa_mod.require_active_profile("u-dup")
        assert exc_503a.value.status_code == 503

        fake_adm.table.return_value.select.return_value.eq.return_value.execute.return_value = SimpleNamespace(
            data=[{"role": 123}]
        )
        with pytest.raises(HTTPException) as exc_503b:
            supa_mod.require_active_profile("u-bad")
        assert exc_503b.value.status_code == 503

    # get_current_user: Authorization header fallback + supabase unconfigured 500 + current_user_id
    req = SimpleNamespace(cookies={}, headers={"Authorization": "Bearer rawtok"}, state=SimpleNamespace())
    with patch.object(supa_mod, "is_supabase_configured", return_value=False):
        with pytest.raises(HTTPException) as exc_unconf:
            supa_mod.get_current_user(req, creds=None)  # type: ignore[arg-type]
        assert exc_unconf.value.status_code == 500

    uid = uuid4()
    assert supa_mod.current_user_id(SimpleNamespace(id=str(uid))) == uid


# ---------------------------------------------------------------------------
# 4. app/main.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_main_lifespan_openapi_and_readiness(monkeypatch):
    # Production key check error
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setattr(main_mod.app_settings, "INTERNAL_SERVICE_KEY", "short")
    with pytest.raises(RuntimeError, match="Production worker credentials"):
        async with main_mod.lifespan(FastAPI()):
            pass

    monkeypatch.setenv("ENVIRONMENT", "development")

    # Lifespan success: pool created, llm generator created, redis created, closed on exit
    fake_pool = MagicMock()
    fake_pool.close = AsyncMock()
    fake_redis = MagicMock()
    test_app = FastAPI()
    with (
        patch("main.create_db_pool", new_callable=AsyncMock, return_value=fake_pool),
        patch("main.create_redis_pool", new_callable=AsyncMock, return_value=fake_redis),
        patch("main.close_redis_pool", new_callable=AsyncMock) as mock_close_redis,
        patch(
            "mindmap_llm.config.get_settings",
            return_value=SimpleNamespace(
                llm=SimpleNamespace(max_output_tokens=100), generation=SimpleNamespace(max_generation_retries=1)
            ),
        ),
        patch("mindmap_llm.providers.registry.get_llm_provider", return_value=MagicMock()),
    ):
        async with main_mod.lifespan(test_app):
            assert test_app.state.pool is fake_pool
            assert test_app.state.redis_pool is fake_redis
        mock_close_redis.assert_awaited_once_with(fake_redis)
        fake_pool.close.assert_awaited_once()

    # Lifespan when pool creation & LLM init both fail -> graceful fallback (lines 86-87, 105-106)
    test_app_fail = FastAPI()
    with (
        patch("main.create_db_pool", new_callable=AsyncMock, side_effect=RuntimeError("no db")),
        patch("main.create_redis_pool", new_callable=AsyncMock, return_value=None),
        patch("mindmap_llm.config.get_settings", side_effect=RuntimeError("no llm")),
    ):
        async with main_mod.lifespan(test_app_fail):
            assert test_app_fail.state.pool is None
            assert test_app_fail.state.llm_generator is None

    # custom_openapi with non-dict schema entry skipped
    main_mod.app.openapi_schema = None
    with patch(
        "main.get_openapi",
        return_value={
            "components": {"schemas": {"Bad": "not-a-dict", "Upload": {"properties": {"file": {}, "files": {}}}}}
        },
    ):
        schema = main_mod.custom_openapi()
        assert schema["components"]["schemas"]["Upload"]["properties"]["file"]["format"] == "binary"
    main_mod.app.openapi_schema = None

    # health_readiness: pool raises, redis ping succeeds
    orig_pool = getattr(main_mod.app.state, "pool", None)
    orig_redis = getattr(main_mod.app.state, "redis_pool", None)
    try:
        bad_pool = MagicMock()
        bad_pool.fetchval = AsyncMock(side_effect=RuntimeError("db down"))
        good_redis = MagicMock()
        good_redis.ping = AsyncMock(return_value=True)
        main_mod.app.state.pool = bad_pool
        main_mod.app.state.redis_pool = good_redis
        resp = Response()
        body = await main_mod.health_readiness(resp)
        assert resp.status_code == 503
        assert body["database"] == "disconnected" and body["redis"] == "connected"
    finally:
        main_mod.app.state.pool = orig_pool
        main_mod.app.state.redis_pool = orig_redis
