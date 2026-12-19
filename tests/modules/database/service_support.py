"""Real owner-loop service bundles for database contract tests."""

from alira.modules.database.src.runtime import _StoreRuntime


class ServiceBundle:
    def __init__(self, db_path=":memory:", *, cache_size=1024):
        self.runtime = _StoreRuntime(
            db_path=db_path, cache_max_size=cache_size, worker_count=1
        )
        self.connection = self.runtime.get_service("database")
        self.cache = self.runtime.get_service("cache")
        self.account = self.runtime.get_service("account")
        self.context = self.runtime.get_service("context")
        self.integration = self.runtime.get_service("integration")
        self.schedule = self.runtime.get_service("schedule")
        self.files = self.runtime.get_service("files")

    async def start(self):
        await self.runtime.start()

    async def stop(self):
        await self.runtime.stop()


async def create_user_and_conversation(
    db: ServiceBundle, monkeypatch, *, user_uid="user-1", conversation_uid="conv-1"
):
    with monkeypatch.context() as patch:
        patch.setattr(db.account, "_new_user_id", lambda: user_uid)
        patch.setattr(db.account, "_new_conversation_id", lambda: conversation_uid)
        created = await db.account.create_user(
            {"user_name": f"name-{user_uid}", "password": "test-password"}
        )
        assert created["code"] == 0, created
        conversation = await db.account.create_conversation(
            {
                "user_uid": user_uid,
                "platform": "web",
                "title": "Initial title",
                "workspace": "/workspace/demo",
            }
        )
        assert conversation == {
            "success": True,
            "code": 0,
            "messages": {"conversation_uid": conversation_uid},
        }
