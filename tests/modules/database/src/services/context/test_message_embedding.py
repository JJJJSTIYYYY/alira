"""Message vector maintenance, isolation and stable node search pagination."""

import asyncio
import struct
import sys
from types import SimpleNamespace

import pytest
from my_llm import ImageContent, ImageSource, ReasoningContent, TextContent
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraToolMessage,
    AliraUserMessage,
)
from alira.modules.database.src.helper.message_embedding import (
    MessageEmbedding,
)
from alira.modules.database.src.schema.embedding import create_embedding_table
from alira.modules.database.src.schema.tables import (
    compressed_context,
    conversations,
    cron_task,
    messages,
    users,
)
from alira.modules.database.src.services.context import (
    service as service_module,
)
from tests.modules.database.service_support import (
    ServiceBundle,
    create_user_and_conversation,
)

PAYLOAD = {"user_uid": "user-1", "conversation_uid": "conv-1"}


def vector(dimension=2, *, related=True):
    values = [1.0, 0.0] if related else [0.0, 1.0]
    return struct.pack(f"{dimension}f", *values, *([0.0] * (dimension - 2)))


@pytest.fixture
def embedding_settings(tmp_path, monkeypatch):
    pytest.importorskip("sqlite_vec")
    model_path = tmp_path / "model-a"
    model_path.mkdir()
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", True)
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_MODEL", str(model_path))
    monkeypatch.setattr(service_module, "VECTOR_DIMENSION", 2)
    encoded = []

    async def encode(self, texts, *, query=False):
        encoded.append((tuple(texts), query))
        return [
            vector(self._dimension, related="recipe" not in value) for value in texts
        ]

    monkeypatch.setattr(MessageEmbedding, "encode", encode)
    return encoded


@pytest.fixture
async def embedding_db(tmp_path, monkeypatch, embedding_settings):
    db = ServiceBundle(tmp_path / "vectors.sqlite3")
    await db.start()
    await create_user_and_conversation(db, monkeypatch)
    try:
        yield db
    finally:
        await db.stop()


@pytest.fixture
async def search_db(tmp_path, monkeypatch, request):
    if request.node.callspec.params["method"] == "search_messages_vec":
        request.getfixturevalue("embedding_settings")
    else:
        monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", False)
    db = ServiceBundle(tmp_path / "search.sqlite3")
    await db.start()
    await create_user_and_conversation(db, monkeypatch)
    try:
        yield db
    finally:
        await db.stop()


async def append(db, uid, *, node=None, body="needle", payload=PAYLOAD):
    message = AliraUserMessage(
        message_uid=uid,
        node_id=uid if node is None else node,
        content=[TextContent(body)],
    )
    result = await db.context.append_message(
        {**payload, "message": message.to_record()}
    )
    assert result["success"], result


async def drain(db):
    if db.context.embeddings._tasks:
        await asyncio.gather(*db.context.embeddings._tasks, return_exceptions=True)


async def index_rows(db, table=None):
    return await db.connection.fetch_all(
        select(table if table is not None else db.context.embeddings.model.table)
    )


async def sync_completed(db):
    submitted = await db.context.sync_messages_embedding()
    assert submitted["success"], submitted
    await asyncio.wait_for(db.context.embeddings._sync_task, timeout=3)
    result = await db.context.get_messages_embedding_sync_status(submitted["messages"])
    assert result["success"], result
    status = result["messages"]
    assert status["status"] == "completed", status
    assert status["error"] is None
    return {key: status[key] for key in ("inserted", "deleted")}


async def test_embedding_uses_only_user_and_assistant_text_bodies(
    embedding_db, embedding_settings
):
    db = embedding_db
    image = ImageContent(ImageSource("url", url="https://example.test/secret.png"))
    samples = [
        AliraUserMessage(
            message_uid="user", content=[TextContent("visible user"), image]
        ),
        AliraAssistantMessage(
            message_uid="assistant",
            content=[ReasoningContent("hidden thought"), TextContent("visible answer")],
            metadata={"secret": "metadata text"},
            extensions={"secret": "extension text"},
        ),
        AliraToolMessage(call_id="call-1", content=[TextContent("hidden tool")]),
        AliraAssistantMessage(content=[ReasoningContent("only reasoning")]),
        AliraUserMessage(content=[image]),
        AliraUserMessage(content=[TextContent("   ")]),
    ]
    for message in samples:
        result = await db.context.append_message(
            {**PAYLOAD, "message": message.to_record()}
        )
        assert result["success"], result
    await drain(db)
    documents = [
        value for batch, query in embedding_settings if not query for value in batch
    ]
    assert documents == ["visible user", "visible answer"]
    assert len(await index_rows(db)) == 2
    indexed = await db.connection.fetch_all(
        select(messages.c.message_uid).where(
            messages.c.id.in_(select(db.context.embeddings.model.table.c.message_id))
        )
    )
    assert {row["message_uid"] for row in indexed} == {"user", "assistant"}


async def test_append_returns_while_embedding_runs_and_stop_drains_it(
    embedding_db, monkeypatch
):
    db = embedding_db
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_encode(self, texts, *, query=False):
        entered.set()
        await release.wait()
        return [vector() for _ in texts]

    monkeypatch.setattr(MessageEmbedding, "encode", blocked_encode)
    try:
        await asyncio.wait_for(append(db, "nonblocking"), timeout=2)
        await asyncio.wait_for(entered.wait(), timeout=2)
        stopping = asyncio.create_task(db.stop())
        await asyncio.sleep(0)
        assert not stopping.done()
    finally:
        release.set()
    await asyncio.wait_for(stopping, timeout=2)
    assert db.connection.engine is None
    await db.start()
    assert len(await index_rows(db)) == 1


async def test_background_failure_keeps_message_and_sync_repairs_index(
    embedding_db, monkeypatch
):
    db = embedding_db
    fake_encode = MessageEmbedding.encode

    async def failed_encode(self, texts, *, query=False):
        raise RuntimeError("embedding unavailable")

    monkeypatch.setattr(MessageEmbedding, "encode", failed_encode)
    await append(db, "retry")
    await drain(db)
    assert (await db.context._read_messages(PAYLOAD))["messages"][0][
        "message_uid"
    ] == "retry"
    assert await index_rows(db) == []
    monkeypatch.setattr(MessageEmbedding, "encode", fake_encode)
    assert await sync_completed(db) == {"inserted": 1, "deleted": 0}
    assert len(await index_rows(db)) == 1


async def test_sync_submissions_share_one_background_task_and_stop_drains_it(
    embedding_db, monkeypatch
):
    db = embedding_db
    await append(db, "history")
    await drain(db)
    await db.connection.execute(delete(db.context.embeddings.model.table))
    assert (await db.context.get_messages_embedding_sync_status())["code"] == 2005
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def blocked_encode(self, texts, *, query=False):
        calls.append(texts)
        entered.set()
        await release.wait()
        return [vector() for _ in texts]

    monkeypatch.setattr(MessageEmbedding, "encode", blocked_encode)
    try:
        responses = await asyncio.wait_for(
            asyncio.gather(
                *(db.context.sync_messages_embedding({}) for _ in range(20))
            ),
            timeout=2,
        )
        assert responses[0]["success"]
        assert all(response == responses[0] for response in responses)
        await asyncio.wait_for(entered.wait(), timeout=2)
        assert calls == [["needle"]]
        task_id = responses[0]["messages"]["task_id"]
        status = await db.context.get_messages_embedding_sync_status(
            {"task_id": task_id}
        )
        assert status["messages"] == {
            "task_id": task_id,
            "status": "running",
            "inserted": 0,
            "deleted": 0,
            "error": None,
        }
        assert await db.context.sync_messages_embedding() == responses[0]
        stopping = asyncio.create_task(db.stop())
        await asyncio.sleep(0)
        assert not stopping.done()
    finally:
        release.set()
    await asyncio.wait_for(stopping, timeout=2)
    completed = await db.context.get_messages_embedding_sync_status(
        {"task_id": task_id}
    )
    assert completed["messages"]["status"] == "completed"
    assert completed["messages"]["inserted"] == 1
    assert status["messages"]["status"] == "running"
    assert db.connection.engine is None
    await db.start()
    assert len(await index_rows(db)) == 1
    assert (await db.context.get_messages_embedding_sync_status())["code"] == 2005


async def test_sync_failure_is_queryable_and_allows_a_new_submission(
    embedding_db, monkeypatch
):
    db = embedding_db
    await append(db, "retry")
    await drain(db)
    await db.connection.execute(delete(db.context.embeddings.model.table))
    original_encode = MessageEmbedding.encode

    async def failed_encode(self, texts, *, query=False):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(MessageEmbedding, "encode", failed_encode)
    submitted = await db.context.sync_messages_embedding()
    assert submitted["success"]
    await asyncio.wait_for(db.context.embeddings._sync_task, timeout=2)
    failed = await db.context.get_messages_embedding_sync_status(submitted["messages"])
    assert failed["messages"] == {
        "task_id": submitted["messages"]["task_id"],
        "status": "failed",
        "inserted": 0,
        "deleted": 0,
        "error": "Internal database service error.",
    }
    monkeypatch.setattr(MessageEmbedding, "encode", original_encode)
    retry = await db.context.sync_messages_embedding()
    assert retry["success"] and retry != submitted
    assert (await db.context.get_messages_embedding_sync_status(submitted["messages"]))[
        "code"
    ] == 2005
    await asyncio.wait_for(db.context.embeddings._sync_task, timeout=2)
    completed = await db.context.get_messages_embedding_sync_status(retry["messages"])
    assert completed["messages"]["status"] == "completed"
    assert completed["messages"]["inserted"] == 1
    assert completed["messages"]["error"] is None


async def test_sync_retains_soft_deleted_vectors_inserts_missing_and_skips_existing(
    embedding_db, embedding_settings
):
    db = embedding_db
    for uid in ("kept", "missing", "deleted"):
        await append(db, uid)
    await drain(db)
    table = db.context.embeddings.model.table
    ids = {
        row["message_uid"]: row["id"]
        for row in await db.connection.fetch_all(
            select(messages.c.id, messages.c.message_uid)
        )
    }
    await db.connection.execute(
        delete(table).where(table.c.message_id == ids["missing"])
    )
    # Soft deletion retains vectors. Physical orphans are rejected by the
    # vector table's message foreign key.
    await db.connection.execute(
        update(messages).where(messages.c.id == ids["deleted"]).values(is_deleted=1)
    )
    with pytest.raises(IntegrityError):
        await db.connection.execute(
            insert(table).values(message_id=999999, embedding=vector())
        )
    await db.connection.execute(
        update(table)
        .where(table.c.message_id == ids["kept"])
        .values(embedding=vector(related=False))
    )
    embedding_settings.clear()
    assert await sync_completed(db) == {"inserted": 1, "deleted": 0}
    assert embedding_settings == [(("needle",), False)]
    rows = {row["message_id"]: row["embedding"] for row in await index_rows(db)}
    assert rows == {
        ids["kept"]: vector(related=False),
        ids["missing"]: vector(),
        ids["deleted"]: vector(),
    }
    embedding_settings.clear()
    assert await sync_completed(db) == {
        "inserted": 0,
        "deleted": 0,
    }
    assert embedding_settings == []


async def test_sync_backfills_all_history_in_bounded_batches_after_enabling(
    embedding_db, embedding_settings, monkeypatch
):
    db = embedding_db
    await db.stop()
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", False)
    await db.start()
    for index in range(129):
        await append(db, f"history-{index}")
    skipped = [
        AliraUserMessage(
            content=[
                ImageContent(ImageSource("url", url="https://example.test/image.png"))
            ]
        ),
        AliraUserMessage(content=[]),
        AliraAssistantMessage(content=[ReasoningContent("only hidden thought")]),
        AliraToolMessage(call_id="history-tool", content=[TextContent("tool result")]),
    ]
    for message in skipped:
        result = await db.context.append_message(
            {**PAYLOAD, "message": message.to_record()}
        )
        assert result["success"], result
    await db.stop()
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", True)
    await db.start()
    assert await index_rows(db) == []
    assert embedding_settings == []
    original_encode = MessageEmbedding.encode
    second_batch = asyncio.Event()
    release = asyncio.Event()

    async def pause_second_batch(self, texts, *, query=False):
        if len(embedding_settings) == 1:
            second_batch.set()
            await release.wait()
        return await original_encode(self, texts, query=query)

    monkeypatch.setattr(MessageEmbedding, "encode", pause_second_batch)
    submitted = await db.context.sync_messages_embedding()
    try:
        await asyncio.wait_for(second_batch.wait(), timeout=2)
        progress = await db.context.get_messages_embedding_sync_status(
            submitted["messages"]
        )
        assert progress["messages"]["status"] == "running"
        assert progress["messages"]["inserted"] == 64
    finally:
        release.set()
    await asyncio.wait_for(db.context.embeddings._sync_task, timeout=2)
    result = await db.context.get_messages_embedding_sync_status(submitted["messages"])
    assert result["messages"]["status"] == "completed"
    assert result["messages"]["inserted"] == 129
    assert progress["messages"]["inserted"] == 64
    assert len(await index_rows(db)) == 129
    assert all(not query and len(batch) <= 64 for batch, query in embedding_settings)
    assert sum(len(batch) for batch, _ in embedding_settings) == 129
    embedding_settings.clear()
    assert await sync_completed(db) == {
        "inserted": 0,
        "deleted": 0,
    }
    assert embedding_settings == []


async def test_models_and_dimensions_are_isolated_and_soft_delete_retains_vectors(
    embedding_db, tmp_path, monkeypatch
):
    db = embedding_db
    await append(db, "model-a-message", node="remove-a")
    await drain(db)
    table_a = db.context.embeddings.model.table
    await db.stop()
    model_b = tmp_path / "model-b"
    model_b.mkdir()
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_MODEL", str(model_b))
    await db.start()
    table_b = db.context.embeddings.model.table
    assert table_b.name != table_a.name
    assert await index_rows(db) == []
    await append(db, "model-b-message", node="remove-b")
    await drain(db)
    assert len(await index_rows(db)) == 1
    assert (await sync_completed(db))["inserted"] == 1
    assert len(await index_rows(db)) == 2
    await db.stop()
    monkeypatch.setattr(service_module, "VECTOR_DIMENSION", 3)
    await db.start()
    table_dimension = db.context.embeddings.model.table
    assert table_dimension.name not in {table_a.name, table_b.name}
    assert await index_rows(db) == []
    await db.stop()
    # Soft deletion retains vectors even when embeddings are disabled.
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", False)
    await db.start()
    deleted = await db.context.delete_messages(
        {**PAYLOAD, "messages": ["remove-a", "remove-b"]}
    )
    assert deleted["success"], deleted
    assert len(await index_rows(db, table_a)) == 1
    assert len(await index_rows(db, table_b)) == 2
    assert await index_rows(db, table_dimension) == []
    assert (await db.account.delete_conversation({**PAYLOAD, "forever": True}))[
        "code"
    ] == 0
    assert await index_rows(db, table_a) == []
    assert await index_rows(db, table_b) == []


async def test_vector_search_filters_invalid_messages_before_page_limit(
    embedding_db, monkeypatch
):
    db = embedding_db
    for index in range(24):
        await append(db, f"visible-{index}")
    await append(db, "irrelevant", body="recipe")
    await append(db, "soft-deleted")
    await drain(db)
    await db.connection.execute(
        update(messages)
        .where(messages.c.message_uid == "soft-deleted")
        .values(is_deleted=1)
    )
    await create_user_and_conversation(
        db, monkeypatch, user_uid="other", conversation_uid="other-conversation"
    )
    await append(
        db,
        "other-user",
        payload={"user_uid": "other", "conversation_uid": "other-conversation"},
    )
    monkeypatch.setattr(
        db.account, "_new_conversation_id", lambda: "deleted-conversation"
    )
    assert (await db.account.create_conversation({"user_uid": "user-1"}))["success"]
    hidden_payload = {"user_uid": "user-1", "conversation_uid": "deleted-conversation"}
    await append(db, "hidden-conversation", payload=hidden_payload)
    assert (await db.account.delete_conversation(hidden_payload))[
        "success"
    ]
    await drain(db)
    result = await db.context._search_records_vec(
        {"user_uid": "user-1", "keyword": "needle"}
    )
    assert result["success"], result
    assert len(result["messages"]) == 20
    assert all(row["message_uid"].startswith("visible-") for row in result["messages"])
    assert all(row["similarity"] == pytest.approx(1.0) for row in result["messages"])
    second = await db.context._search_records_vec(
        {"user_uid": "user-1", "keyword": "needle", "cursor": result["next_cursor"]}
    )
    assert len(second["messages"]) == 4
    broader = await db.context._search_records_vec(
        {"user_uid": "user-1", "keyword": "needle", "min_similarity": 0.0}
    )
    assert "irrelevant" in {row["message_uid"] for row in broader["messages"]}
    invalid = await db.context._search_records_vec(
        {"user_uid": "user-1", "keyword": "needle", "min_similarity": 1.1}
    )
    assert invalid["success"] is True
    assert invalid["code"] == 1001
    scoped = await db.context._search_records_vec(
        {
            "user_uid": "user-1",
            "conversation_uid": "other-conversation",
            "keyword": "needle",
        }
    )
    assert scoped["messages"] == []


@pytest.mark.parametrize("method", ["search_messages", "search_messages_vec"])
async def test_search_pages_unique_nodes_by_timestamp_with_scoped_cursor_ties(
    search_db, monkeypatch, method
):
    db = search_db
    monkeypatch.setattr(db.account, "_new_conversation_id", lambda: "conv-2")
    assert (await db.account.create_conversation({"user_uid": "user-1"}))["success"]
    for conv in ("conv-1", "conv-2"):
        payload = {"user_uid": "user-1", "conversation_uid": conv}
        for index in range(25):
            await append(db, f"{conv}-{index}", node=f"node-{index}", payload=payload)
        await append(db, f"{conv}-duplicate", node="node-0", payload=payload)
    await drain(db)
    # Force timestamp ties across conversations and a first message newer than
    # its later append, so ordering must use timestamp before msg_cursor.
    await db.connection.execute(
        update(messages).values(timestamp="2026-01-01 00:00:00")
    )
    await db.connection.execute(
        update(messages)
        .where(messages.c.message_uid == "conv-1-0")
        .values(timestamp="2026-01-02 00:00:00")
    )
    representatives = {}
    for conv in ("conv-1", "conv-2"):
        rows = (
            await db.context._read_messages(
                {"user_uid": "user-1", "conversation_uid": conv}
            )
        )["messages"]
        for row in rows:
            key = (conv, row["node_id"])
            order = (row["timestamp"], row["msg_cursor"], conv)
            if key not in representatives or order > representatives[key][0]:
                representatives[key] = (order, row["message_uid"])
    expected = [uid for _, uid in sorted(representatives.values(), reverse=True)]
    found = []
    cursor = None
    sizes = []
    for _ in range(4):
        result = await getattr(
            db.context,
            "_search_records_vec"
            if method == "search_messages_vec"
            else "_search_records",
        )({"user_uid": "user-1", "keyword": "needle", "cursor": cursor})
        assert result["success"], result
        sizes.append(len(result["messages"]))
        found.extend(row["message_uid"] for row in result["messages"])
        cursor = result["next_cursor"]
        if cursor is None:
            break
    assert sizes[:3] == [20, 20, 10]
    assert found == expected
    assert len(set(found)) == 50


async def test_empty_node_ids_represent_independent_messages(embedding_db):
    db = embedding_db
    await append(db, "empty-node-1", node="")
    await append(db, "empty-node-2", node="")
    await drain(db)
    for method in (db.context._search_records, db.context._search_records_vec):
        result = await method({"user_uid": "user-1", "keyword": "needle"})
        assert {row["message_uid"] for row in result["messages"]} == {
            "empty-node-1",
            "empty-node-2",
        }


async def test_disabled_vector_search_delegates_to_text_search(tmp_path, monkeypatch):
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", False)
    db = ServiceBundle(tmp_path / "disabled.sqlite3")
    payload = {"user_uid": "user-1", "keyword": "needle", "cursor": {"msg_cursor": 4}}
    expected = {"code": 0, "success": True, "messages": [], "next_cursor": None}
    seen = []

    async def search(received):
        seen.append(received)
        return expected

    monkeypatch.setattr(db.context, "_search_records", search)
    await db.start()
    try:
        assert await db.context._search_records_vec(payload) is expected
        assert seen == [payload]
        assert (await db.context.sync_messages_embedding())["code"] == 2004
        tables = await db.connection.fetch_all(
            text("SELECT name FROM sqlite_master WHERE type='table'")
        )
        assert not any(row["name"].startswith("messages_embedding_") for row in tables)
    finally:
        await db.stop()


@pytest.mark.parametrize("prompt_name", [None, "web_search_query"])
async def test_local_encoder_loads_lazily_and_uses_configured_prompts(
    tmp_path, monkeypatch, prompt_name
):
    np = pytest.importorskip("numpy")
    calls = []

    class Model:
        def __init__(self, model_path, *, local_files_only, **kwargs):
            self.prompts = {"web_search_query": "retrieval instruction"}
            calls.append(("load", model_path, local_files_only, kwargs))

        def get_embedding_dimension(self):
            return 2

        def encode_document(self, texts, **kwargs):
            calls.append(("document", texts, kwargs))
            return np.array([[1.0, 0.0] for _ in texts], dtype=np.float64)

        def encode_query(self, texts, **kwargs):
            calls.append(("query", texts, kwargs))
            return np.array([[1.0, 0.0] for _ in texts], dtype=np.float64)

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=Model)
    )
    embedding = MessageEmbedding(
        str(tmp_path),
        2,
        device="cpu",
        prompts={"document": "passage: "},
        query_prompt_name=prompt_name,
        document_prompt_name="document",
        trust_remote_code=True,
        model_kwargs={"dtype": "float16"},
        max_seq_length=512,
        batch_size=4,
        normalize_embeddings=False,
    )
    assert calls == []
    assert await embedding.encode([]) == []
    assert calls == []
    assert await embedding.encode(["body"]) == [vector()]
    assert await embedding.encode(["question"], query=True) == [vector()]
    assert calls[0] == (
        "load",
        str(tmp_path.resolve()),
        True,
        {
            "device": "cpu",
            "prompts": {"document": "passage: "},
            "trust_remote_code": True,
            "model_kwargs": {"dtype": "float16"},
            "truncate_dim": None,
        },
    )
    assert embedding._model.max_seq_length == 512
    assert calls[1][0] == "document"
    assert calls[2][0] == "query"
    assert calls[1][2] == {
        "prompt_name": "document",
        "precision": "float32",
        "show_progress_bar": False,
        "batch_size": 4,
        "normalize_embeddings": False,
    }
    assert calls[2][2] == {**calls[1][2], "prompt_name": prompt_name}
    assert sum(call[0] == "load" for call in calls) == 1
    await embedding.close()
    assert embedding._model is None


@pytest.mark.parametrize(
    "options",
    [
        {"prompts": {"document": "passage: "}},
        {"document_prompt_name": "passage"},
        {"model_kwargs": {"dtype": "float16"}},
        {"truncate_dim": 2},
        {"max_seq_length": 512},
        {"normalize_embeddings": False},
    ],
)
def test_document_encoding_configuration_isolates_vector_tables(tmp_path, options):
    baseline = MessageEmbedding(str(tmp_path), 2)
    configured = MessageEmbedding(str(tmp_path), 2, **options)
    assert configured.table.name != baseline.table.name
    repeated = MessageEmbedding(str(tmp_path), 2, **options)
    assert configured.table.name == repeated.table.name


def test_query_selection_device_and_batch_size_reuse_vector_table(tmp_path):
    baseline = MessageEmbedding(str(tmp_path), 2)
    configured = MessageEmbedding(
        str(tmp_path), 2, query_prompt_name="retrieval", device="cpu", batch_size=4
    )
    assert configured.table.name == baseline.table.name


async def test_native_embeddings_round_trip_through_sqlalchemy_and_sqlite_vec(
    tmp_path, monkeypatch
):
    pytest.importorskip("sqlite_vec")
    st = pytest.importorskip("sentence_transformers")
    modules = pytest.importorskip("sentence_transformers.sentence_transformer.modules")
    model_path = tmp_path / "model"
    model = st.SentenceTransformer(
        modules=[modules.BoW(["cat", "dog", "bird"])], device="cpu"
    )
    model.save_pretrained(str(model_path))
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", True)
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_MODEL", str(model_path))
    monkeypatch.setattr(service_module, "VECTOR_DIMENSION", 2)
    monkeypatch.setattr(
        service_module,
        "SQLITE_EMBEDDING_OPTIONS",
        {
            "device": "cpu",
            "truncate_dim": 2,
            "batch_size": 1,
            "normalize_embeddings": False,
            "prompts": {
                "document": "cat cat ",
                "query": "dog ",
                "retrieval": "cat ",
            },
            "query_prompt_name": "retrieval",
        },
    )
    db = ServiceBundle(tmp_path / "native-vectors.sqlite3")
    await db.start()
    try:
        await create_user_and_conversation(db, monkeypatch)
        await append(db, "native-message", body="bird")
        await drain(db)
        stored = await index_rows(db)
        assert len(stored) == 1
        assert stored[0]["embedding"] == struct.pack("2f", 2.0, 0.0)
        result = await db.context._search_records_vec(
            {"user_uid": "user-1", "keyword": "bird", "min_similarity": 0.9}
        )
        assert result["success"], result
        assert [row["message_uid"] for row in result["messages"]] == ["native-message"]
        assert result["messages"][0]["similarity"] == pytest.approx(1.0)
        table_name = db.context.embeddings.model.table.name
        await db.stop()
        monkeypatch.setattr(
            service_module,
            "SQLITE_EMBEDDING_OPTIONS",
            {**service_module.SQLITE_EMBEDDING_OPTIONS, "query_prompt_name": None},
        )
        await db.start()
        assert db.context.embeddings.model.table.name == table_name
        result = await db.context._search_records_vec(
            {"user_uid": "user-1", "keyword": "bird", "min_similarity": 0.9}
        )
        assert result["success"], result
        assert result["messages"] == []
    finally:
        await db.stop()


async def test_local_encoder_rejects_model_dimension_mismatch(tmp_path, monkeypatch):
    class Model:
        def __init__(self, model_path, **kwargs):
            pass

        def get_embedding_dimension(self):
            return 640

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", SimpleNamespace(SentenceTransformer=Model)
    )
    embedding = MessageEmbedding(str(tmp_path), 2)
    with pytest.raises(ValueError, match="dimension 640.*VECTOR_DIMENSION=2"):
        await embedding.encode(["body"])
    assert embedding._model is None


async def test_cancelled_sync_still_drains_indexing_and_releases_model(
    embedding_db, monkeypatch
):
    db = embedding_db
    await append(db, "history")
    await drain(db)
    await db.connection.execute(delete(db.context.embeddings.model.table))
    entered = asyncio.Event()
    release = asyncio.Event()

    async def blocked_encode(self, texts, *, query=False):
        entered.set()
        await release.wait()
        return [vector() for _ in texts]

    monkeypatch.setattr(MessageEmbedding, "encode", blocked_encode)
    await db.context.sync_messages_embedding()
    await asyncio.wait_for(entered.wait(), timeout=2)
    sync = db.context.embeddings._sync_task
    sync.cancel()
    await asyncio.gather(sync, return_exceptions=True)
    entered.clear()
    await append(db, "committed-before-stop")
    await asyncio.wait_for(entered.wait(), timeout=2)

    stopping = asyncio.create_task(db.stop())
    try:
        await asyncio.sleep(0)
        assert not stopping.done()
        assert db.context.embeddings.model is not None
    finally:
        release.set()
    result = await asyncio.gather(stopping, return_exceptions=True)

    assert isinstance(result[0], asyncio.CancelledError)
    assert db.context.embeddings.model is None
    assert db.context.embeddings._tasks == set()
    assert db.context._vector_hook is None
    assert db.connection.engine is None
    await db.context.stop()


async def test_vectors_load_without_replacing_the_open_in_memory_connection(
    embedding_settings,
):
    from alira.modules.database.src.services.cache import CacheService
    from alira.modules.database.src.services.context import ContextService
    from alira.modules.database.src.services.database import (
        DatabaseConnection,
    )

    connection = DatabaseConnection(":memory:")
    context = ContextService(connection, CacheService())
    await connection.start()
    try:
        await connection.execute(text("CREATE TABLE sentinel (value INTEGER)"))
        await connection.execute(text("INSERT INTO sentinel VALUES (7)"))
        await context.start()
        model = context.embeddings.model
        await context.start()
        assert context.embeddings.model is model
        assert await connection.fetch_all(text("SELECT value FROM sentinel")) == [
            {"value": 7}
        ]
        assert (await connection.fetch_all(text("SELECT vec_version() AS version")))[0][
            "version"
        ]
        await context.stop()
        await context.start()
        assert await connection.fetch_all(text("SELECT value FROM sentinel")) == [
            {"value": 7}
        ]
    finally:
        await context.stop()
        await connection.stop()


async def test_account_deletion_cascades_owned_rows_vectors_and_cached_messages(
    embedding_db, monkeypatch, token_settings
):
    db = embedding_db
    await append(db, "alice-message")
    summary = AliraCompressedMessage(
        message_uid="summary",
        node_id="summary",
        parent_id="alice-message",
        content=[TextContent("summary")],
    )
    assert (
        await db.context.create_compressed_context(
            {**PAYLOAD, "message": summary.to_record()}
        )
    )["code"] == 0
    assert (
        await db.schedule.create_cron_task(
            {**PAYLOAD, "task_name": "task", "exec_time": "2026-12-20T12:00:00"}
        )
    )["code"] == 0
    await db.context.list_messages(PAYLOAD)
    assert db.cache.get("memo:user-1:conv-1") is not None
    login = await db.account.verify_user(
        {"user_uid": "user-1", "password": "test-password"}
    )
    token = login["messages"]["token"]
    await create_user_and_conversation(
        db, monkeypatch, user_uid="other", conversation_uid="other-conversation"
    )
    await append(
        db,
        "bob-message",
        payload={"user_uid": "other", "conversation_uid": "other-conversation"},
    )
    await drain(db)
    # Account deletion must also cascade through inactive model tables.
    inactive = create_embedding_table("a" * 64, 2)
    async with db.connection.transaction() as connection:
        await connection.run_sync(inactive.create)
    ids = await db.connection.fetch_all(select(messages.c.id))
    await db.connection.execute(
        insert(inactive),
        [{"message_id": row["id"], "embedding": vector()} for row in ids],
    )
    other_cache = {"unchanged": True}
    db.cache.set("memo:other:other-conversation", other_cache)
    assert (await db.account.delete_account({"user_uid": "user-1", "forever": True}))["code"] == 0
    assert (await db.account.verify_token({"token": token}))["code"] == 2006
    for table in (users, conversations, messages, compressed_context, cron_task):
        assert (
            await db.connection.fetch_all(
                select(table).where(table.c.user_uid == "user-1")
            )
            == []
        )
    assert db.cache.get("memo:user-1:conv-1") is None
    assert db.cache.get("chain:user-1:conv-1") is None
    assert db.cache.get("memo:other:other-conversation") is other_cache
    remaining = await db.connection.fetch_all(select(messages.c.id))
    assert [row["message_id"] for row in await index_rows(db)] == [remaining[0]["id"]]
    assert [row["message_id"] for row in await index_rows(db, inactive)] == [
        remaining[0]["id"]
    ]


async def test_pending_encoding_cannot_reinsert_deleted_account_vectors_or_reused_ids(
    embedding_db, monkeypatch
):
    db = embedding_db
    alice_started, bob_started, alice_release, bob_release = (
        asyncio.Event() for _ in range(4)
    )

    async def blocked_encode(self, texts, *, query=False):
        if texts == ["alice pending"]:
            alice_started.set()
            await alice_release.wait()
            return [vector(related=True)]
        bob_started.set()
        await bob_release.wait()
        return [vector(related=False)]

    monkeypatch.setattr(MessageEmbedding, "encode", blocked_encode)
    try:
        await append(db, "alice-pending", body="alice pending")
        await asyncio.wait_for(alice_started.wait(), timeout=5)
        alice_task = next(iter(db.context.embeddings._tasks))
        original = await db.connection.fetch_all(select(messages.c.id))
        assert (await db.account.delete_account({"user_uid": "user-1", "forever": True}))["code"] == 0
        await create_user_and_conversation(
            db, monkeypatch, user_uid="other", conversation_uid="other-conversation"
        )
        await append(
            db,
            "bob-new",
            body="bob new",
            payload={"user_uid": "other", "conversation_uid": "other-conversation"},
        )
        await asyncio.wait_for(bob_started.wait(), timeout=5)
        assert await db.connection.fetch_all(select(messages.c.id)) == original
        alice_release.set()
        await asyncio.wait_for(alice_task, timeout=5)
        assert await index_rows(db) == []
        bob_release.set()
        await drain(db)
        assert await index_rows(db) == [
            {"message_id": original[0]["id"], "embedding": vector(related=False)}
        ]
    finally:
        alice_release.set()
        bob_release.set()
        await drain(db)


@pytest.fixture
async def binary_embedding_db(tmp_path, monkeypatch):
    """Exercise ordinary vector rows and filtering without the sqlite-vec extra."""
    monkeypatch.setattr(service_module, "SQLITE_EMBEDDING_ENABLE", False)
    db = ServiceBundle(tmp_path / "binary-vectors.sqlite3")
    await db.start()
    try:
        await create_user_and_conversation(db, monkeypatch)
        table = create_embedding_table("b" * 64, 2)
        async with db.connection.transaction() as connection:
            await connection.run_sync(table.create)
            await connection.run_sync(
                lambda sync: sync.connection.dbapi_connection.create_function(
                    "vec_distance_cosine", 2, lambda _left, _right: 0.0
                )
            )

        async def encode(texts, *, query=False):
            return [vector() for _ in texts]

        async def close():
            pass

        db.context.embeddings.initialize(
            SimpleNamespace(table=table, encode=encode, close=close)
        )
        yield db
    finally:
        await db.stop()


@pytest.mark.parametrize("target", ["message", "conversation", "account"])
async def test_soft_deletion_and_sync_retain_vectors_while_search_hides_them(
    binary_embedding_db, target
):
    db = binary_embedding_db
    await append(db, "retained-message")
    await drain(db)
    before = await index_rows(db)
    assert len(before) == 1
    found = await db.context.search_messages_vec({**PAYLOAD, "keyword": "needle"})
    assert [message.message_uid for message in found["messages"]["messages"]] == [
        "retained-message"
    ]

    if target == "message":
        result = await db.context.delete_messages(
            {**PAYLOAD, "messages": ["retained-message"]}
        )
    else:
        result = await getattr(db.account, f"delete_{target}")(PAYLOAD)
    assert result["code"] == 0
    assert await index_rows(db) == before
    assert await sync_completed(db) == {"inserted": 0, "deleted": 0}
    assert await index_rows(db) == before
    hidden = await db.context.search_messages_vec({**PAYLOAD, "keyword": "needle"})
    assert hidden["messages"]["messages"] == []

    deletion = (
        db.account.delete_account if target == "account" else db.account.delete_conversation
    )
    assert (await deletion({**PAYLOAD, "forever": True}))["code"] == 0
    assert await index_rows(db) == []
