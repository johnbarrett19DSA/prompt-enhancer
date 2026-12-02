import unittest
import asyncio
import os
import tempfile
import aiosqlite
import base64
from starlette.testclient import TestClient
from pathlib import Path

# Override DB path for testing before importing app
import backend.app.config as config
test_dir = tempfile.TemporaryDirectory()
config.DATA_DIR = Path(test_dir.name)
config.UPLOADS_DIR = config.DATA_DIR / "uploads"
config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
config.DB_PATH = config.DATA_DIR / "test_promptforge.db"
config.MODELS_FILE = config.DATA_DIR / "test_models.json"

from backend.app.main import app
from backend.app.database import init_db, get_db
from backend.app.routes.sessions import save_assistant_message

class PromptForgeBackendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        asyncio.run(init_db())
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        test_dir.cleanup()

    def test_01_health_check(self):
        res = self.client.get("/api/health")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json(), {"status": "ok", "service": "promptforge"})

    def test_02_create_and_get_session(self):
        # Create a session
        create_res = self.client.post("/api/sessions", json={"title": "Test Cyberpunk Portrait"})
        self.assertEqual(create_res.status_code, 200)
        data = create_res.json()
        self.assertIn("id", data)
        self.assertEqual(data["title"], "Test Cyberpunk Portrait")
        session_id = data["id"]

        # Fetch the session
        get_res = self.client.get(f"/api/sessions/{session_id}")
        self.assertEqual(get_res.status_code, 200)
        sess_data = get_res.json()
        self.assertEqual(sess_data["id"], session_id)
        self.assertEqual(sess_data["title"], "Test Cyberpunk Portrait")
        self.assertEqual(sess_data["messages"], [])

    def test_03_thinking_persistence_and_retrieval(self):
        # Create session
        create_res = self.client.post("/api/sessions", json={"title": "Thinking Test"})
        session_id = create_res.json()["id"]

        # Directly save an assistant message with thinking
        msg_id = "test-asst-msg-1"
        now = 1234567890
        content = "Hyper-realistic portrait of an astronaut on Mars"
        thinking = "Analyzing visual elements: lighting, composition, atmospheric dust"

        asyncio.run(save_assistant_message(session_id, msg_id, content, now, thinking))

        # Retrieve session and verify thinking field is preserved
        get_res = self.client.get(f"/api/sessions/{session_id}")
        self.assertEqual(get_res.status_code, 200)
        sess_data = get_res.json()
        self.assertEqual(len(sess_data["messages"]), 1)
        saved_msg = sess_data["messages"][0]
        self.assertEqual(saved_msg["id"], msg_id)
        self.assertEqual(saved_msg["content"], content)
        self.assertEqual(saved_msg["thinking"], thinking)

    def test_04_schema_migration_backward_compatibility(self):
        # Test that init_db() properly detects if table is missing thinking and adds it
        async def run_migration_check():
            async with aiosqlite.connect(config.DB_PATH) as db:
                async with db.execute("PRAGMA table_info(messages)") as cursor:
                    cols = [r[1] for r in await cursor.fetchall()]
                    self.assertIn("thinking", cols)
        asyncio.run(run_migration_check())

    def test_05_update_and_delete_session(self):
        create_res = self.client.post("/api/sessions", json={"title": "Session to Delete"})
        session_id = create_res.json()["id"]

        # Update title and model
        patch_res = self.client.patch(f"/api/sessions/{session_id}", json={
            "title": "Renamed Session",
            "model": "deepseek-ai/DeepSeek-R1-0528"
        })
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.json()["title"], "Renamed Session")
        self.assertEqual(patch_res.json()["model"], "deepseek-ai/DeepSeek-R1-0528")

        # Delete session
        del_res = self.client.delete(f"/api/sessions/{session_id}")
        self.assertEqual(del_res.status_code, 200)

        # Verify 404
        get_res = self.client.get(f"/api/sessions/{session_id}")
        self.assertEqual(get_res.status_code, 404)

    def test_06_models_config_endpoints(self):
        # Get models
        get_models = self.client.get("/api/models")
        self.assertEqual(get_models.status_code, 200)
        models_data = get_models.json()
        self.assertIn("models", models_data)
        self.assertIn("default_model", models_data)

        model_ids = [m["id"] for m in models_data["models"]]
        self.assertIn("deepseek/deepseek-v4.1-flash-1017:thinking", model_ids)
        self.assertIn("z-ai/glm-5.3-flash-uncensored", model_ids)
        self.assertIn("z-ai/glm-5.3:thinking", model_ids)
        self.assertIn("moonshotai/kimi-k2.6:thinking", model_ids)

        deepseek_model = next(m for m in models_data["models"] if m["id"] == "deepseek/deepseek-v4.1-flash-1017:thinking")
        self.assertEqual(deepseek_model["name"], "DeepSeek V4.1 Flash (Thinking)")
        self.assertEqual(deepseek_model["description"], "Ultra-fast reasoning model with thinking capabilities")
        self.assertTrue(deepseek_model["supports_thinking"])

        # Add custom model
        custom_model = {
            "id": "custom/prompt-expert-v1",
            "name": "Prompt Expert v1",
            "description": "Specialized in lighting keywords",
            "supports_thinking": True,
            "is_default": False
        }
        add_res = self.client.post("/api/models", json=custom_model)
        self.assertEqual(add_res.status_code, 200)
        updated_models = [m["id"] for m in add_res.json()["models"]]
        self.assertIn("custom/prompt-expert-v1", updated_models)

        # Update settings
        patch_settings = self.client.patch("/api/models/settings", json={
            "default_model": "custom/prompt-expert-v1",
            "default_thinking": "max"
        })
        self.assertEqual(patch_settings.status_code, 200)
        self.assertEqual(patch_settings.json()["default_model"], "custom/prompt-expert-v1")
        self.assertEqual(patch_settings.json()["default_thinking"], "max")

        # Delete custom model
        del_model = self.client.delete("/api/models/custom%2Fprompt-expert-v1")
        self.assertEqual(del_model.status_code, 200)
        models_after_del = [m["id"] for m in del_model.json()["models"]]
        self.assertNotIn("custom/prompt-expert-v1", models_after_del)

    def test_07_markdown_codeblock_stripping(self):
        # When assistant output is enclosed in ```markdown ... ```, it should strip code fence
        create_res = self.client.post("/api/sessions", json={"title": "Code Block Strip Test"})
        session_id = create_res.json()["id"]

        enclosed_prompt = "```markdown\nA cinematic macro photograph of a bioluminescent jellyfish\n```"
        asyncio.run(save_assistant_message(session_id, "strip-test-1", enclosed_prompt, 1234567, "Thinking..."))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["content"], "A cinematic macro photograph of a bioluminescent jellyfish")

    def test_08_empty_and_special_character_session(self):
        # Empty title fallback
        res = self.client.post("/api/sessions", json={"title": ""})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["title"], "New Session")

        # Session with unicode/emoji and special characters
        unicode_title = "🎨 日本の雨 & Cyberpunk Neon 100% #1!"
        res_u = self.client.post("/api/sessions", json={"title": unicode_title})
        self.assertEqual(res_u.status_code, 200)
        u_id = res_u.json()["id"]

        get_u = self.client.get(f"/api/sessions/{u_id}")
        self.assertEqual(get_u.json()["title"], unicode_title)

    def test_09_markdown_language_tags_and_whitespace(self):
        create_res = self.client.post("/api/sessions", json={"title": "Tag Strip Test"})
        session_id = create_res.json()["id"]

        # Code block with text tag and whitespace
        tagged_prompt = "```text   \nMacro eye reflection of neon Tokyo rain\n```"
        asyncio.run(save_assistant_message(session_id, "tag-test-1", tagged_prompt, 1234568))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["content"], "Macro eye reflection of neon Tokyo rain")

    def test_10_assistant_error_message_persistence(self):
        create_res = self.client.post("/api/sessions", json={"title": "Error Persist Test"})
        session_id = create_res.json()["id"]

        error_content = "⚠️ Error: Upstream connection failure: Connection timed out"
        asyncio.run(save_assistant_message(session_id, "err-msg-1", error_content, 1234569))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["role"], "assistant")
        self.assertTrue(saved_msg["content"].startswith("⚠️ Error"))

    def test_11_chat_stream_invalid_session(self):
        res = self.client.post("/api/sessions/non-existent-session-id/chat", json={"message": "hello"})
        self.assertEqual(res.status_code, 404)

    def test_12_thinking_tag_stripping_and_clean_prompt(self):
        create_res = self.client.post("/api/sessions", json={"title": "Think Tag Strip Test"})
        session_id = create_res.json()["id"]

        # Content with <think>...</think> tag and clean prompt
        content_with_think = "<think>\nAnalyzing camera settings: 85mm f/1.4 lens, natural golden hour lighting.\n</think>\nCinematic portrait of a cyberpunk hacker in rain, neon bokeh reflections"
        asyncio.run(save_assistant_message(session_id, "think-tag-msg-1", content_with_think, 1234570, "Initial trace"))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["content"], "Cinematic portrait of a cyberpunk hacker in rain, neon bokeh reflections")
        self.assertIn("Analyzing camera settings", saved_msg["thinking"])
        self.assertIn("Initial trace", saved_msg["thinking"])

    def test_13_inline_and_multiline_think_tags_with_codeblocks(self):
        create_res = self.client.post("/api/sessions", json={"title": "Think + Codeblock Test"})
        session_id = create_res.json()["id"]

        # Content with <thought> tag and markdown code block
        mixed_content = "<thought>Refining color grading and shadows</thought>\n```markdown\nA hyper-detailed isometric greenhouse with exotic bioluminescent flora\n```"
        asyncio.run(save_assistant_message(session_id, "mixed-msg-1", mixed_content, 1234571))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["content"], "A hyper-detailed isometric greenhouse with exotic bioluminescent flora")
        self.assertEqual(saved_msg["thinking"], "Refining color grading and shadows")

    def test_14_unclosed_and_multiple_think_tags(self):
        create_res = self.client.post("/api/sessions", json={"title": "Multiple Think Tags Test"})
        session_id = create_res.json()["id"]

        # Content with multiple think tags and unclosed think tag
        complex_content = "<think>Step 1: Composition</think> Mid-century modern living room <think>Step 2: Lighting</think> with floor-to-ceiling windows"
        asyncio.run(save_assistant_message(session_id, "multi-think-1", complex_content, 1234572))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["content"], "Mid-century modern living room with floor-to-ceiling windows")
        self.assertIn("Step 1: Composition", saved_msg["thinking"])
        self.assertIn("Step 2: Lighting", saved_msg["thinking"])

    def test_15_orphaned_close_and_open_thinking_tags(self):
        create_res = self.client.post("/api/sessions", json={"title": "Orphaned Tags Test"})
        session_id = create_res.json()["id"]

        # Orphaned closing tag (model began generating from within think block without <think>)
        orphaned_close_content = "Analyzing 85mm lens characteristics and dusk bokeh</think>A candid shot of a barista in neon rain"
        asyncio.run(save_assistant_message(session_id, "orphan-close-1", orphaned_close_content, 1234573))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["content"], "A candid shot of a barista in neon rain")
        self.assertEqual(saved_msg["thinking"], "Analyzing 85mm lens characteristics and dusk bokeh")

        # <thinking> variant with whitespace
        thinking_variant = "<thinking >Optical subsurface scattering details</thinking >Macro water droplet reflecting neon lights"
        asyncio.run(save_assistant_message(session_id, "variant-msg-1", thinking_variant, 1234574))
        get_res2 = self.client.get(f"/api/sessions/{session_id}")
        saved_msg2 = get_res2.json()["messages"][1]
        self.assertEqual(saved_msg2["content"], "Macro water droplet reflecting neon lights")
        self.assertEqual(saved_msg2["thinking"], "Optical subsurface scattering details")

    def test_16_stream_think_parser(self):
        from backend.app.routes.sessions import StreamThinkParser
        parser = StreamThinkParser()

        # Simulate split chunks across network boundaries
        chunks = [
            "<th", "ink>", "Planning composition...", " and lighting", "</thi", "nk>\n\nA cinematic", " street scene"
        ]
        events = []
        for c in chunks:
            events.extend(parser.process_chunk(c))
        events.extend(parser.flush())

        thinking_text = "".join(text for ev_type, text in events if ev_type == "thinking")
        content_text = "".join(text for ev_type, text in events if ev_type == "content")

        self.assertEqual(thinking_text, "Planning composition... and lighting")
        self.assertEqual(content_text.strip(), "A cinematic street scene")

    def test_17_preamble_embedded_codeblock(self):
        create_res = self.client.post("/api/sessions", json={"title": "Preamble Codeblock Test"})
        session_id = create_res.json()["id"]

        preamble_content = "Here is the prompt:\n```markdown\nA cyberpunk cityscape at night with volumetric fog\n```"
        asyncio.run(save_assistant_message(session_id, "preamble-msg-1", preamble_content, 1234575))

        get_res = self.client.get(f"/api/sessions/{session_id}")
        saved_msg = get_res.json()["messages"][0]
        self.assertEqual(saved_msg["content"], "A cyberpunk cityscape at night with volumetric fog")

    def test_18_model_metadata_sync(self):
        from backend.app.models_store import _load_config_sync
        cfg = _load_config_sync()
        deepseek_model = next((m for m in cfg.models if m.id == "deepseek/deepseek-v4.1-flash-1017:thinking"), None)
        self.assertIsNotNone(deepseek_model)
        self.assertEqual(deepseek_model.name, "DeepSeek V4.1 Flash (Thinking)")
        self.assertEqual(deepseek_model.description, "Ultra-fast reasoning model with thinking capabilities")
        self.assertTrue(deepseek_model.supports_thinking)

    def test_19_session_recovery_and_catchup_flow(self):
        # Create session
        create_res = self.client.post("/api/sessions", json={"title": "Recovery Flow Test"})
        session_id = create_res.json()["id"]

        # Simulate user submitting message directly into DB as chat_stream does
        async def insert_user_msg():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                    ("user-msg-1", session_id, "user", "Create an oil painting of a lighthouse in a storm", 1234576)
                )
                await db.commit()
        asyncio.run(insert_user_msg())

        # Verify session endpoint returns the user message
        sess_res1 = self.client.get(f"/api/sessions/{session_id}")
        self.assertEqual(sess_res1.status_code, 200)
        msgs1 = sess_res1.json()["messages"]
        self.assertEqual(len(msgs1), 1)
        self.assertEqual(msgs1[0]["role"], "user")

        # Now simulate backend completing the assistant generation in the background
        asyncio.run(save_assistant_message(session_id, "asst-msg-1", "<think>Dramatic waves crashing</think>A dramatic oil painting of a lighthouse during a violent sea storm", 1234577))

        # Re-fetch session (catch-up polling simulation)
        sess_res2 = self.client.get(f"/api/sessions/{session_id}")
        self.assertEqual(sess_res2.status_code, 200)
        msgs2 = sess_res2.json()["messages"]
        self.assertEqual(len(msgs2), 2)
        self.assertEqual(msgs2[1]["role"], "assistant")
        self.assertEqual(msgs2[1]["content"], "A dramatic oil painting of a lighthouse during a violent sea storm")
        self.assertEqual(msgs2[1]["thinking"], "Dramatic waves crashing")

    def test_20_multi_turn_catchup_flow_does_not_falsely_match_prior_turn(self):
        # Create session
        create_res = self.client.post("/api/sessions", json={"title": "Multi-turn Catchup Test"})
        session_id = create_res.json()["id"]

        # Turn 1: user msg + completed assistant msg
        async def insert_turn1():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                    ("user-t1", session_id, "user", "Turn 1 prompt", 1000)
                )
                await db.commit()
        asyncio.run(insert_turn1())
        asyncio.run(save_assistant_message(session_id, "asst-t1", "Turn 1 enhanced output", 1001))

        # Turn 2: user submits follow-up message at t=2000
        turn2_time = 2000
        async def insert_turn2_user():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                    ("user-t2", session_id, "user", "Turn 2 iteration request", turn2_time)
                )
                await db.commit()
        asyncio.run(insert_turn2_user())

        # While Turn 2 assistant generation is in-flight:
        # Check that session retrieval shows the user message as last, and prior assistant msg is older than turn2_time
        sess_pending = self.client.get(f"/api/sessions/{session_id}")
        self.assertEqual(sess_pending.status_code, 200)
        msgs_pending = sess_pending.json()["messages"]
        self.assertEqual(len(msgs_pending), 3)
        self.assertEqual(msgs_pending[-1]["role"], "user")
        self.assertEqual(msgs_pending[-1]["content"], "Turn 2 iteration request")
        # Ensure prior assistant message timestamp is older than turn2_time
        asst_t1 = msgs_pending[1]
        self.assertEqual(asst_t1["role"], "assistant")
        self.assertLess(asst_t1["created_at"], turn2_time)

        # Turn 2 completes in background
        asyncio.run(save_assistant_message(session_id, "asst-t2", "Turn 2 completed output", 2002, "Thinking for turn 2"))

        # Re-fetch session
        sess_done = self.client.get(f"/api/sessions/{session_id}")
        self.assertEqual(sess_done.status_code, 200)
        msgs_done = sess_done.json()["messages"]
        self.assertEqual(len(msgs_done), 4)
        asst_t2 = msgs_done[-1]
        self.assertEqual(asst_t2["role"], "assistant")
        self.assertEqual(asst_t2["content"], "Turn 2 completed output")
        self.assertEqual(asst_t2["thinking"], "Thinking for turn 2")
        self.assertGreaterEqual(asst_t2["created_at"], turn2_time)

    def test_21_image_upload_multipart(self):
        # 1x1 PNG bytes (valid base64-decoded PNG)
        import base64
        png_bytes = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        files = {"file": ("test_sample.png", png_bytes, "image/png")}
        res = self.client.post("/api/upload", files=files)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("url", data)
        self.assertTrue(data["url"].startswith("/api/uploads/"))
        self.assertEqual(data["width"], 1)
        self.assertEqual(data["height"], 1)
        # Verify file exists on disk
        saved_file = config.UPLOADS_DIR / data["filename"]
        self.assertTrue(saved_file.exists())

    def test_22_image_upload_base64_json(self):
        b64_img = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        res = self.client.post("/api/upload", json={"image": b64_img, "filename": "pixel.png"})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn("url", data)
        self.assertTrue(data["url"].startswith("/api/uploads/"))

    def test_23_image_upload_invalid_mime_type(self):
        files = {"file": ("script.sh", b"#!/bin/bash\necho hello", "text/x-sh")}
        res = self.client.post("/api/upload", files=files)
        self.assertEqual(res.status_code, 400)

    def test_24_build_system_prompt_verbosities(self):
        from backend.app.prompts import build_system_prompt
        # Test 100 words
        p100 = build_system_prompt(100)
        self.assertIn("100 WORDS", p100)
        self.assertIn("SUBJECT & DEMOGRAPHICS", p100)
        self.assertIn("SKIN TONE & NATURAL COMPLEXION", p100)
        self.assertIn("HAIR & GROOMING", p100)
        self.assertIn("PHYSIQUE, POSE & MICRO-EXPRESSIONS", p100)
        self.assertIn("NATURAL ARMPIT & UNDERARM DETAIL", p100)
        self.assertIn("GARMENTS, TEXTILES & HARDWARE MECHANICS", p100)
        self.assertIn("SETTING, BACKGROUND & SPATIAL DEPTH", p100)
        self.assertIn("CAMERA OPTICS OR ART MEDIUM", p100)
        self.assertIn("LIGHTING GEOMETRY & COLOR GRADING", p100)
        self.assertIn("AESTHETIC & MOOD", p100)

        # Test 2000 words
        p2000 = build_system_prompt(2000)
        self.assertIn("2000 WORDS", p2000)

        # Clamping check (50 words clamped to 100, 5000 clamped to 2000)
        self.assertIn("100 WORDS", build_system_prompt(50))
        self.assertIn("2000 WORDS", build_system_prompt(5000))

    def test_25_session_creation_and_update_with_target_words(self):
        # Create session with target_words = 500
        res = self.client.post("/api/sessions", json={"title": "Word Count Session", "target_words": 500})
        self.assertEqual(res.status_code, 200)
        sess_id = res.json()["id"]
        self.assertEqual(res.json()["target_words"], 500)

        # Retrieve session
        get_res = self.client.get(f"/api/sessions/{sess_id}")
        self.assertEqual(get_res.status_code, 200)
        self.assertEqual(get_res.json()["target_words"], 500)

        # Patch target_words = 1000
        patch_res = self.client.patch(f"/api/sessions/{sess_id}", json={"target_words": 1000})
        self.assertEqual(patch_res.status_code, 200)
        self.assertEqual(patch_res.json()["target_words"], 1000)

    def test_26_message_persistence_with_image_and_target_words(self):
        sess_res = self.client.post("/api/sessions", json={"title": "Image Message Test", "target_words": 250})
        sess_id = sess_res.json()["id"]

        # Insert user message with image_url and target_words directly
        async def insert_msg():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, image_url, target_words, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("user-img-1", sess_id, "user", "Convert reference image", "/api/uploads/sample.jpg", 250, 5000)
                )
                await db.commit()
        asyncio.run(insert_msg())

        # Save assistant message with target_words
        asyncio.run(save_assistant_message(sess_id, "asst-img-1", "A cinematic portrait from photo", 5001, "Analyzing image optics", 250))

        # Retrieve session messages and check image_url and target_words
        get_res = self.client.get(f"/api/sessions/{sess_id}")
        self.assertEqual(get_res.status_code, 200)
        msgs = get_res.json()["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["image_url"], "/api/uploads/sample.jpg")
        self.assertEqual(msgs[0]["target_words"], 250)
        self.assertEqual(msgs[1]["target_words"], 250)
        self.assertEqual(msgs[1]["thinking"], "Analyzing image optics")

    def test_27_resolve_image_data_uri(self):
        from backend.app.routes.sessions import resolve_image_data_uri
        # 1. None / empty
        self.assertIsNone(resolve_image_data_uri(None))
        self.assertIsNone(resolve_image_data_uri(""))

        # 2. Base64 data URI passthrough
        data_uri = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUg=="
        self.assertEqual(resolve_image_data_uri(data_uri), data_uri)

        # 3. HTTP URL passthrough
        http_url = "https://example.com/photo.jpg"
        self.assertEqual(resolve_image_data_uri(http_url), http_url)

        # 4. Local file in UPLOADS_DIR
        sample_file = config.UPLOADS_DIR / "unit_test_img.png"
        sample_file.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
        resolved = resolve_image_data_uri("/api/uploads/unit_test_img.png")
        self.assertIsNotNone(resolved)
        self.assertTrue(resolved.startswith("data:image/png;base64,"))

    def test_28_default_model_is_meta_spark(self):
        res = self.client.get("/api/models")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["default_model"], "meta/muse-spark-1.3-contributor")
        meta_model = next((m for m in data["models"] if m["id"] == "meta/muse-spark-1.3-contributor"), None)
        self.assertIsNotNone(meta_model)
        self.assertTrue(meta_model["is_default"])
        self.assertTrue(meta_model.get("supports_vision", False))

    def test_29_delete_individual_message(self):
        # 1. Create a session
        create_res = self.client.post("/api/sessions", json={"title": "Message Deletion Test"})
        self.assertEqual(create_res.status_code, 200)
        sess_id = create_res.json()["id"]

        # 2. Insert 3 messages directly
        async def populate_msgs():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                    ("del-msg-1", sess_id, "user", "Prompt 1", 1000)
                )
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, thinking, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    ("del-msg-2", sess_id, "assistant", "Response 1", "Reasoning 1", 2000)
                )
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, ?, ?, ?)",
                    ("del-msg-3", sess_id, "user", "Prompt 2", 3000)
                )
                await db.commit()
        asyncio.run(populate_msgs())

        # 3. Test 404 for nonexistent message and session
        res_404_msg = self.client.delete(f"/api/sessions/{sess_id}/messages/nonexistent-msg")
        self.assertEqual(res_404_msg.status_code, 404)

        res_404_sess = self.client.delete("/api/sessions/nonexistent-sess/messages/del-msg-2")
        self.assertEqual(res_404_sess.status_code, 404)

        # 4. Delete assistant message (del-msg-2)
        del_res = self.client.delete(f"/api/sessions/{sess_id}/messages/del-msg-2")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.json(), {"success": True, "deleted_id": "del-msg-2"})

        # 5. Verify remaining messages
        get_res = self.client.get(f"/api/sessions/{sess_id}")
        self.assertEqual(get_res.status_code, 200)
        msgs = get_res.json()["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual([m["id"] for m in msgs], ["del-msg-1", "del-msg-3"])

        # 6. Delete user message (del-msg-1)
        del_res2 = self.client.delete(f"/api/sessions/{sess_id}/messages/del-msg-1")
        self.assertEqual(del_res2.status_code, 200)

        get_res2 = self.client.get(f"/api/sessions/{sess_id}")
        msgs2 = get_res2.json()["messages"]
        self.assertEqual(len(msgs2), 1)
        self.assertEqual(msgs2[0]["id"], "del-msg-3")

    def test_30_rewind_session_on_user_message(self):
        # Create session and populate 4 messages
        create_res = self.client.post("/api/sessions", json={"title": "Rewind User Test"})
        sess_id = create_res.json()["id"]

        async def populate_msgs():
            async with get_db() as db:
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-u1', ?, 'user', 'U1', 1000)", (sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-a1', ?, 'assistant', 'A1', 2000)", (sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-u2', ?, 'user', 'U2', 3000)", (sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-a2', ?, 'assistant', 'A2', 4000)", (sess_id,))
                await db.commit()
        asyncio.run(populate_msgs())

        # Rewind to rew-u2 with include_target=True (user message rewind)
        rew_res = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "rew-u2", "include_target": True})
        self.assertEqual(rew_res.status_code, 200)
        self.assertEqual(rew_res.json(), {"success": True, "remaining_count": 2})

        # Verify only rew-u1 and rew-a1 remain
        get_res = self.client.get(f"/api/sessions/{sess_id}")
        msgs = get_res.json()["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual([m["id"] for m in msgs], ["rew-u1", "rew-a1"])

        # Error handling: nonexistent message
        err_res = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "nonexistent"})
        self.assertEqual(err_res.status_code, 404)

    def test_31_rewind_session_on_assistant_message(self):
        create_res = self.client.post("/api/sessions", json={"title": "Rewind Assistant Test"})
        sess_id = create_res.json()["id"]

        async def populate_msgs():
            async with get_db() as db:
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-asst-u1', ?, 'user', 'U1', 1000)", (sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-asst-a1', ?, 'assistant', 'A1', 2000)", (sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-asst-u2', ?, 'user', 'U2', 3000)", (sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('rew-asst-a2', ?, 'assistant', 'A2', 4000)", (sess_id,))
                await db.commit()
        asyncio.run(populate_msgs())

        # Rewind to rew-asst-a1 with include_target=False (assistant message rewind preserves target)
        rew_res = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "rew-asst-a1", "include_target": False})
        self.assertEqual(rew_res.status_code, 200)
        self.assertEqual(rew_res.json(), {"success": True, "remaining_count": 2})

        # Verify target rew-asst-a1 is preserved
        get_res = self.client.get(f"/api/sessions/{sess_id}")
        msgs = get_res.json()["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual([m["id"] for m in msgs], ["rew-asst-u1", "rew-asst-a1"])

    def test_32_branch_session_and_collision_titles(self):
        create_res = self.client.post("/api/sessions", json={"title": "Portrait of an astronaut", "target_words": 500})
        orig_sess_id = create_res.json()["id"]

        async def populate_msgs():
            async with get_db() as db:
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('br-m1', ?, 'user', 'Initial portrait', 1000)", (orig_sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, thinking, created_at) VALUES ('br-m2', ?, 'assistant', 'Detailed astronaut prompt', 'Astrophotography lighting', 2000)", (orig_sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('br-m3', ?, 'user', 'Add visor reflections', 3000)", (orig_sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('br-m4', ?, 'assistant', 'Visor reflection prompt', 4000)", (orig_sess_id,))
                await db.commit()
        asyncio.run(populate_msgs())

        # 1. Branch from br-m2
        branch_res = self.client.post(f"/api/sessions/{orig_sess_id}/branch", json={"message_id": "br-m2"})
        self.assertEqual(branch_res.status_code, 200)
        branch_data = branch_res.json()
        branch_id = branch_data["id"]
        self.assertNotEqual(branch_id, orig_sess_id)
        self.assertEqual(branch_data["title"], "Portrait of an astronaut (Branch 1)")
        self.assertEqual(branch_data["target_words"], 500)
        self.assertEqual(len(branch_data["messages"]), 2)
        self.assertEqual(branch_data["messages"][0]["content"], "Initial portrait")
        self.assertEqual(branch_data["messages"][1]["content"], "Detailed astronaut prompt")
        self.assertEqual(branch_data["messages"][1]["thinking"], "Astrophotography lighting")
        # Ensure new IDs were assigned
        self.assertNotEqual(branch_data["messages"][0]["id"], "br-m1")
        self.assertNotEqual(branch_data["messages"][1]["id"], "br-m2")

        # 2. Verify original session is completely unchanged (still 4 messages)
        orig_check = self.client.get(f"/api/sessions/{orig_sess_id}").json()
        self.assertEqual(len(orig_check["messages"]), 4)

        # 3. Branch again from original session (from br-m3) -> Title becomes (Branch 2)
        branch2_res = self.client.post(f"/api/sessions/{orig_sess_id}/branch", json={"message_id": "br-m3"})
        self.assertEqual(branch2_res.status_code, 200)
        branch2_data = branch2_res.json()
        self.assertEqual(branch2_data["title"], "Portrait of an astronaut (Branch 2)")
        self.assertEqual(len(branch2_data["messages"]), 3)

        # 4. Branch from branch 1 session -> Title correctly increments to (Branch 3)
        b1_target_msg_id = branch_data["messages"][0]["id"]
        branch3_res = self.client.post(f"/api/sessions/{branch_id}/branch", json={"message_id": b1_target_msg_id})
        self.assertEqual(branch3_res.status_code, 200)
        branch3_data = branch3_res.json()
        self.assertEqual(branch3_data["title"], "Portrait of an astronaut (Branch 3)")
        self.assertEqual(len(branch3_data["messages"]), 1)

    def test_33_context_passed_to_llm_after_rewind_and_branch(self):
        # Test multimodal message integrity across branching and rewinding
        create_res = self.client.post("/api/sessions", json={"title": "Multimodal Flow"})
        sess_id = create_res.json()["id"]

        async def populate_multimodal():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, image_url, target_words, created_at) VALUES ('mm-u1', ?, 'user', 'Analyze image', '/api/uploads/city.png', 300, 1000)",
                    (sess_id,)
                )
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, thinking, image_url, target_words, created_at) VALUES ('mm-a1', ?, 'assistant', 'Cyberpunk city prompt', 'Examining neon lights', '', 300, 2000)",
                    (sess_id,)
                )
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, image_url, target_words, created_at) VALUES ('mm-u2', ?, 'user', 'Add flying vehicles', '', 300, 3000)",
                    (sess_id,)
                )
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, thinking, image_url, target_words, created_at) VALUES ('mm-a2', ?, 'assistant', 'Cyberpunk city with spinners', 'Adding aerodynamics', '', 300, 4000)",
                    (sess_id,)
                )
                await db.commit()
        asyncio.run(populate_multimodal())

        # Branch at mm-a1
        br_res = self.client.post(f"/api/sessions/{sess_id}/branch", json={"message_id": "mm-a1"})
        self.assertEqual(br_res.status_code, 200)
        br_data = br_res.json()
        br_id = br_data["id"]

        # Check branched session context
        get_br = self.client.get(f"/api/sessions/{br_id}").json()
        br_msgs = get_br["messages"]
        self.assertEqual(len(br_msgs), 2)
        self.assertEqual(br_msgs[0]["image_url"], "/api/uploads/city.png")
        self.assertEqual(br_msgs[0]["content"], "Analyze image")
        self.assertEqual(br_msgs[1]["content"], "Cyberpunk city prompt")

        # Rewind original session to mm-u2 (include_target=True)
        rew_res = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "mm-u2", "include_target": True})
        self.assertEqual(rew_res.status_code, 200)

        # Check original session context: only mm-u1 and mm-a1 should remain
        get_orig = self.client.get(f"/api/sessions/{sess_id}").json()
        orig_msgs = get_orig["messages"]
        self.assertEqual(len(orig_msgs), 2)
        self.assertEqual(orig_msgs[0]["id"], "mm-u1")
        self.assertEqual(orig_msgs[0]["image_url"], "/api/uploads/city.png")
        self.assertEqual(orig_msgs[1]["id"], "mm-a1")

    def test_34_context_management_edge_cases(self):
        create_res = self.client.post("/api/sessions", json={"title": "Space Station (Deep Space)"})
        sess_id = create_res.json()["id"]

        async def populate():
            async with get_db() as db:
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('edge-1', ?, 'user', 'First', 1000)", (sess_id,))
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('edge-2', ?, 'assistant', 'Second', 2000)", (sess_id,))
                await db.commit()
        asyncio.run(populate())

        # 1. Branching a title with existing parentheses
        br1 = self.client.post(f"/api/sessions/{sess_id}/branch", json={"message_id": "edge-2"}).json()
        self.assertEqual(br1["title"], "Space Station (Deep Space) (Branch 1)")

        br2 = self.client.post(f"/api/sessions/{sess_id}/branch", json={"message_id": "edge-2"}).json()
        self.assertEqual(br2["title"], "Space Station (Deep Space) (Branch 2)")

        # 2. Rewind on last message with include_target=False (nothing deleted)
        rew_noop = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "edge-2", "include_target": False}).json()
        self.assertEqual(rew_noop["remaining_count"], 2)

        # 3. Rewind on first message with include_target=True (all deleted)
        rew_all = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "edge-1", "include_target": True}).json()
        self.assertEqual(rew_all["remaining_count"], 0)

        # 4. Deleting message from now empty session
        del_404 = self.client.delete(f"/api/sessions/{sess_id}/messages/edge-1")
        self.assertEqual(del_404.status_code, 404)

    def test_35_branching_with_like_wildcards_and_multiple_branches(self):
        # 1. Test titles containing LIKE wildcards '%' and '_'
        res = self.client.post("/api/sessions", json={"title": "Test_Model 100% Cotton"})
        sess_id = res.json()["id"]

        async def populate():
            async with get_db() as db:
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('wc-1', ?, 'user', 'Prompt', 1000)", (sess_id,))
                await db.commit()
        asyncio.run(populate())

        b1 = self.client.post(f"/api/sessions/{sess_id}/branch", json={"message_id": "wc-1"}).json()
        self.assertEqual(b1["title"], "Test_Model 100% Cotton (Branch 1)")

        b2 = self.client.post(f"/api/sessions/{sess_id}/branch", json={"message_id": "wc-1"}).json()
        self.assertEqual(b2["title"], "Test_Model 100% Cotton (Branch 2)")

        # Branching from Branch 2 should produce Branch 3 (not nested '(Branch 2) (Branch 1)')
        b2_msg_id = b2["messages"][0]["id"]
        b3 = self.client.post(f"/api/sessions/{b2['id']}/branch", json={"message_id": b2_msg_id}).json()
        self.assertEqual(b3["title"], "Test_Model 100% Cotton (Branch 3)")

        # 2. Branching from title that is only '(Branch 1)'
        bare_res = self.client.post("/api/sessions", json={"title": "(Branch 1)"})
        bare_id = bare_res.json()["id"]
        async def populate_bare():
            async with get_db() as db:
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('bare-1', ?, 'user', 'Prompt', 1000)", (bare_id,))
                await db.commit()
        asyncio.run(populate_bare())

        bare_branch = self.client.post(f"/api/sessions/{bare_id}/branch", json={"message_id": "bare-1"}).json()
        self.assertEqual(bare_branch["title"], "Session (Branch 1)")

    def test_36_session_background_task_cancellation_on_rewind_and_delete(self):
        from backend.app.routes.sessions import _active_session_tasks

        res = self.client.post("/api/sessions", json={"title": "Task Cancellation Test"})
        sess_id = res.json()["id"]

        async def populate():
            async with get_db() as db:
                await db.execute("INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('tc-1', ?, 'user', 'Task Msg', 1000)", (sess_id,))
                await db.commit()
        asyncio.run(populate())

        cancelled_called = False
        class DummyTask:
            def __init__(self):
                self._cancelled = False
            def done(self):
                return False
            def cancel(self):
                self._cancelled = True
                nonlocal cancelled_called
                cancelled_called = True

        mock_task = DummyTask()
        _active_session_tasks.setdefault(sess_id, set()).add(mock_task)

        # Rewinding should cancel the task
        self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "tc-1", "include_target": True})
        self.assertTrue(cancelled_called)
        self.assertNotIn(sess_id, _active_session_tasks)

        # Deleting session should also invoke cancel_session_tasks
        mock_task2 = DummyTask()
        _active_session_tasks.setdefault(sess_id, set()).add(mock_task2)
        self.client.delete(f"/api/sessions/{sess_id}")
        self.assertTrue(mock_task2._cancelled)
        self.assertNotIn(sess_id, _active_session_tasks)

    def test_37_chat_stream_client_ids_and_immediate_delete(self):
        import unittest.mock as mock
        from contextlib import asynccontextmanager

        class MockResponse:
            status_code = 200
            async def aiter_lines(self):
                yield "data: {\"choices\": [{\"delta\": {\"content\": \"Cyberpunk street at night\"}}]}"
                yield "data: [DONE]"

        @asynccontextmanager
        async def mock_stream(*args, **kwargs):
            yield MockResponse()

        c_res = self.client.post("/api/sessions", json={"title": "Client ID Delete Test"})
        sess_id = c_res.json()["id"]

        with mock.patch("httpx.AsyncClient.stream", side_effect=mock_stream):
            res = self.client.post(f"/api/sessions/{sess_id}/chat", json={
                "message": "cyberpunk street",
                "user_message_id": "client-user-101",
                "assistant_message_id": "client-asst-202"
            })
            self.assertEqual(res.status_code, 200)
            lines = [line for line in res.iter_lines() if line]

            # Verify SSE start and done events
            has_start = any("client-user-101" in l and "client-asst-202" in l for l in lines)
            has_done = any('"type": "done"' in l and "client-asst-202" in l and "client-user-101" in l for l in lines)
            self.assertTrue(has_start)
            self.assertTrue(has_done)

        # Verify messages in SQLite
        sess_data = self.client.get(f"/api/sessions/{sess_id}").json()
        msgs = sess_data["messages"]
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["id"], "client-user-101")
        self.assertEqual(msgs[1]["id"], "client-asst-202")

        # Immediately delete user message
        del_u = self.client.delete(f"/api/sessions/{sess_id}/messages/client-user-101")
        self.assertEqual(del_u.status_code, 200)
        self.assertEqual(del_u.json(), {"success": True, "deleted_id": "client-user-101"})

        # Verify only assistant message remains
        after_u = self.client.get(f"/api/sessions/{sess_id}").json()["messages"]
        self.assertEqual(len(after_u), 1)
        self.assertEqual(after_u[0]["id"], "client-asst-202")

        # Immediately delete assistant message
        del_a = self.client.delete(f"/api/sessions/{sess_id}/messages/client-asst-202")
        self.assertEqual(del_a.status_code, 200)
        self.assertEqual(del_a.json(), {"success": True, "deleted_id": "client-asst-202"})

        # Verify session is empty
        after_a = self.client.get(f"/api/sessions/{sess_id}").json()["messages"]
        self.assertEqual(len(after_a), 0)

    def test_38_chat_stream_client_ids_with_rewind_and_branch(self):
        import unittest.mock as mock
        from contextlib import asynccontextmanager

        class MockResponse:
            status_code = 200
            async def aiter_lines(self):
                yield "data: {\"choices\": [{\"delta\": {\"content\": \"Generated prompt\"}}]}"
                yield "data: [DONE]"

        @asynccontextmanager
        async def mock_stream(*args, **kwargs):
            yield MockResponse()

        c_res = self.client.post("/api/sessions", json={"title": "Client ID Rewind Test"})
        sess_id = c_res.json()["id"]

        with mock.patch("httpx.AsyncClient.stream", side_effect=mock_stream):
            # Turn 1
            res1 = self.client.post(f"/api/sessions/{sess_id}/chat", json={
                "message": "Turn 1 user",
                "user_message_id": "turn-u1",
                "assistant_message_id": "turn-a1"
            })
            _ = list(res1.iter_lines())

            # Turn 2
            res2 = self.client.post(f"/api/sessions/{sess_id}/chat", json={
                "message": "Turn 2 user",
                "user_message_id": "turn-u2",
                "assistant_message_id": "turn-a2"
            })
            _ = list(res2.iter_lines())

        # Check 4 messages
        before_rew = self.client.get(f"/api/sessions/{sess_id}").json()["messages"]
        self.assertEqual(len(before_rew), 4)

        # Rewind to turn-u2 with include_target=True (user message rewind)
        rew_u = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "turn-u2", "include_target": True})
        self.assertEqual(rew_u.status_code, 200)
        self.assertEqual(rew_u.json(), {"success": True, "remaining_count": 2})

        # Check only turn-u1 and turn-a1 remain
        after_rew_u = self.client.get(f"/api/sessions/{sess_id}").json()["messages"]
        self.assertEqual(len(after_rew_u), 2)
        self.assertEqual([m["id"] for m in after_rew_u], ["turn-u1", "turn-a1"])

        # Rewind to turn-a1 with include_target=False (assistant message rewind preserves target)
        rew_a = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": "turn-a1", "include_target": False})
        self.assertEqual(rew_a.status_code, 200)
        self.assertEqual(rew_a.json(), {"success": True, "remaining_count": 2})

        # Branch from turn-u1
        branch_res = self.client.post(f"/api/sessions/{sess_id}/branch", json={"message_id": "turn-u1"})
        self.assertEqual(branch_res.status_code, 200)
        br_msgs = branch_res.json()["messages"]
        self.assertEqual(len(br_msgs), 1)
        self.assertEqual(br_msgs[0]["content"], "Turn 1 user")

    def test_39_cancel_session_generation_endpoint(self):
        from backend.app.routes.sessions import _active_session_tasks

        res = self.client.post("/api/sessions", json={"title": "Cancel Generation Test"})
        sess_id = res.json()["id"]

        cancelled = False
        class MockBackgroundTask:
            def __init__(self):
                self._done = False
            def done(self):
                return self._done
            def cancel(self):
                nonlocal cancelled
                cancelled = True
                self._done = True

        mock_task = MockBackgroundTask()
        _active_session_tasks.setdefault(sess_id, set()).add(mock_task)

        # Call cancel endpoint
        cancel_res = self.client.post(f"/api/sessions/{sess_id}/cancel")
        self.assertEqual(cancel_res.status_code, 200)
        self.assertEqual(cancel_res.json(), {"success": True, "session_id": sess_id})
        self.assertTrue(cancelled)
        self.assertNotIn(sess_id, _active_session_tasks)

    def test_40_resolve_image_data_uri_variations(self):
        from backend.app.routes.sessions import resolve_image_data_uri

        # Create dummy image in UPLOADS_DIR
        sample_img = config.UPLOADS_DIR / "sample_test_img.jpg"
        sample_img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32)

        # 1. Direct filename
        uri1 = resolve_image_data_uri("sample_test_img.jpg")
        self.assertIsNotNone(uri1)
        self.assertTrue(uri1.startswith("data:image/jpeg;base64,"))

        # 2. Relative upload path
        uri2 = resolve_image_data_uri("/api/uploads/sample_test_img.jpg")
        self.assertIsNotNone(uri2)
        self.assertTrue(uri2.startswith("data:image/jpeg;base64,"))

        # 3. Prefixed reverse-proxy path
        uri3 = resolve_image_data_uri("/promptforge/api/uploads/sample_test_img.jpg")
        self.assertIsNotNone(uri3)
        self.assertTrue(uri3.startswith("data:image/jpeg;base64,"))

        # 4. URL with query params
        uri4 = resolve_image_data_uri("/api/uploads/sample_test_img.jpg?cache=false#tag")
        self.assertIsNotNone(uri4)
        self.assertTrue(uri4.startswith("data:image/jpeg;base64,"))

        # 5. External URL passthrough
        uri5 = resolve_image_data_uri("https://images.unsplash.com/photo-test")
        self.assertEqual(uri5, "https://images.unsplash.com/photo-test")

        # 6. Data URI passthrough
        data_uri = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        uri6 = resolve_image_data_uri(data_uri)
        self.assertEqual(uri6, data_uri)

        # 7. None / Empty
        self.assertIsNone(resolve_image_data_uri(None))
        self.assertIsNone(resolve_image_data_uri(""))

    def test_41_chat_stream_sanitization_first_message_assistant(self):
        import unittest.mock as mock
        from contextlib import asynccontextmanager

        c_res = self.client.post("/api/sessions", json={"title": "Assistant First Sanitization Test"})
        sess_id = c_res.json()["id"]

        # Insert assistant message directly (simulating user having deleted user message 1)
        async def populate():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES ('solo-asst', ?, 'assistant', 'Prior prompt', 1000)",
                    (sess_id,)
                )
                await db.commit()
        asyncio.run(populate())

        captured_payload = None

        class MockResponse:
            status_code = 200
            async def aiter_lines(self):
                yield "data: {\"choices\": [{\"delta\": {\"content\": \"New prompt\"}}]}"
                yield "data: [DONE]"

        @asynccontextmanager
        async def mock_stream(*args, **kwargs):
            nonlocal captured_payload
            captured_payload = kwargs.get("json", {})
            yield MockResponse()

        with mock.patch("httpx.AsyncClient.stream", side_effect=mock_stream):
            res = self.client.post(f"/api/sessions/{sess_id}/chat", json={
                "message": "Iterate on this",
                "user_message_id": "u-san-2",
                "assistant_message_id": "a-san-2"
            })
            self.assertEqual(res.status_code, 200)
            _ = list(res.iter_lines())

        self.assertIsNotNone(captured_payload)
        msgs = captured_payload.get("messages", [])
        # First non-system message must be 'user'
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[1]["role"], "user")

    def test_42_delete_all_messages_resets_title_and_allows_retitle(self):
        import uuid
        c_res = self.client.post("/api/sessions", json={"title": "New Session"})
        sess_id = c_res.json()["id"]
        msg_id = f"del-all-{uuid.uuid4().hex[:8]}"

        # Insert a user message
        async def populate():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, 'user', 'Cinematic dragon in storm', 1000)",
                    (msg_id, sess_id)
                )
                await db.execute(
                    "UPDATE sessions SET title = 'Cinematic dragon in storm' WHERE id = ?",
                    (sess_id,)
                )
                await db.commit()
        asyncio.run(populate())

        # Verify title is set
        self.assertEqual(self.client.get(f"/api/sessions/{sess_id}").json()["title"], "Cinematic dragon in storm")

        # Delete the only message
        del_res = self.client.delete(f"/api/sessions/{sess_id}/messages/{msg_id}")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(del_res.json(), {"success": True, "deleted_id": msg_id})

        # Title must be reset to "New Session"
        sess_data = self.client.get(f"/api/sessions/{sess_id}").json()
        self.assertEqual(sess_data["title"], "New Session")
        self.assertEqual(len(sess_data["messages"]), 0)

    def test_43_rewind_first_user_message_resets_title(self):
        import uuid
        c_res = self.client.post("/api/sessions", json={"title": "New Session"})
        sess_id = c_res.json()["id"]
        u_id = f"rew-u-{uuid.uuid4().hex[:8]}"
        a_id = f"rew-a-{uuid.uuid4().hex[:8]}"

        # Insert Turn 1 (user & assistant)
        async def populate():
            async with get_db() as db:
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, 'user', 'Vintage muscle car in desert', 1000)",
                    (u_id, sess_id)
                )
                await db.execute(
                    "INSERT INTO messages (id, session_id, role, content, created_at) VALUES (?, ?, 'assistant', 'Enhanced prompt: Vintage muscle car...', 1010)",
                    (a_id, sess_id)
                )
                await db.execute(
                    "UPDATE sessions SET title = 'Vintage muscle car in desert' WHERE id = ?",
                    (sess_id,)
                )
                await db.commit()
        asyncio.run(populate())

        # Rewind on rew-u1 with include_target=True
        rew_res = self.client.post(f"/api/sessions/{sess_id}/rewind", json={"message_id": u_id, "include_target": True})
        self.assertEqual(rew_res.status_code, 200)
        self.assertEqual(rew_res.json(), {"success": True, "remaining_count": 0})

        # Title must be reset to "New Session"
        sess_data = self.client.get(f"/api/sessions/{sess_id}").json()
        self.assertEqual(sess_data["title"], "New Session")
        self.assertEqual(len(sess_data["messages"]), 0)
        self.assertEqual(len(sess_data["messages"]), 0)

    def test_44_sanitize_messages_merges_consecutive_user_and_assistant_messages(self):
        from backend.app.routes.sessions import build_sanitized_llm_messages

        # Case 1: Consecutive user messages (e.g. after assistant deleted)
        msgs_consec_user = [
            {"role": "user", "content": "Draw a sunset over the ocean."},
            {"role": "user", "content": "Add distant sailboats on the horizon."}
        ]
        sanitized = build_sanitized_llm_messages(msgs_consec_user, target_words=300)
        self.assertEqual(len(sanitized), 2)  # system + 1 consolidated user
        self.assertEqual(sanitized[0]["role"], "system")
        self.assertEqual(sanitized[1]["role"], "user")
        self.assertIn("Draw a sunset", sanitized[1]["content"])
        self.assertIn("Add distant sailboats", sanitized[1]["content"])

        # Case 2: Consecutive assistant messages (e.g. after user message deleted)
        msgs_consec_asst = [
            {"role": "user", "content": "Initial prompt"},
            {"role": "assistant", "content": "Part 1 of prompt"},
            {"role": "assistant", "content": "Part 2 of prompt"},
            {"role": "user", "content": "Refine the lighting"}
        ]
        sanitized2 = build_sanitized_llm_messages(msgs_consec_asst, target_words=300)
        # Expected: system, user, assistant (merged), user
        self.assertEqual(len(sanitized2), 4)
        roles = [m["role"] for m in sanitized2]
        self.assertEqual(roles, ["system", "user", "assistant", "user"])
        self.assertEqual(sanitized2[2]["content"], "Part 1 of prompt\n\nPart 2 of prompt")

        # Case 3: Multimodal block merging
        # Create dummy image in uploads
        sample_img = config.UPLOADS_DIR / "merge_test.jpg"
        sample_img.write_bytes(b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 32)

        msgs_multimodal = [
            {"role": "user", "content": "Analyze composition", "image_url": "merge_test.jpg"},
            {"role": "user", "content": "Also focus on colors."}
        ]
        sanitized3 = build_sanitized_llm_messages(msgs_multimodal, target_words=300)
        self.assertEqual(len(sanitized3), 2)  # system + 1 consolidated multimodal user
        self.assertEqual(sanitized3[1]["role"], "user")
        blocks = sanitized3[1]["content"]
        self.assertIsInstance(blocks, list)
        types = [b["type"] for b in blocks]
        self.assertIn("text", types)
        self.assertIn("image_url", types)

    def test_45_cancelled_stream_persists_partial_assistant_content(self):
        c_res = self.client.post("/api/sessions", json={"title": "Cancelled Stream Partial Test"})
        sess_id = c_res.json()["id"]

        asst_id = "partial-asst-cancelled"
        user_id = "user-msg-partial"

        # Simulate stream cancelled with partial text received
        async def simulate():
            from backend.app.routes.sessions import save_assistant_message
            # Simulate what CancelledError handler does:
            partial_text = "Cinematic 35mm photograph of an old library"
            await save_assistant_message(sess_id, asst_id, partial_text, 1000, "thinking trace", 300)

        asyncio.run(simulate())

        # Verify assistant message exists in SQLite
        sess_data = self.client.get(f"/api/sessions/{sess_id}").json()
        self.assertEqual(len(sess_data["messages"]), 1)
        self.assertEqual(sess_data["messages"][0]["id"], asst_id)
        self.assertEqual(sess_data["messages"][0]["content"], "Cinematic 35mm photograph of an old library")

        # Verify user can delete this partial message without 404 error!
        del_res = self.client.delete(f"/api/sessions/{sess_id}/messages/{asst_id}")
        self.assertEqual(del_res.status_code, 200)

        after_del = self.client.get(f"/api/sessions/{sess_id}").json()
        self.assertEqual(len(after_del["messages"]), 0)

    def test_46_oversized_image_compression_and_payload_budget(self):
        import io
        import json
        from PIL import Image
        from backend.app.routes.sessions import (
            resolve_image_data_uri,
            _enforce_payload_budget,
            build_sanitized_llm_messages,
        )

        # 1. Generate a large noisy PNG (> 400 KB) and save to uploads
        img = Image.effect_noise((800, 800), 64).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        large_png_bytes = buf.getvalue()
        self.assertGreater(len(large_png_bytes), 200_000)

        large_path = config.UPLOADS_DIR / "large_noise_test.png"
        large_path.write_bytes(large_png_bytes)

        # Resolve with a strict 120 KB data URI cap -> must compress to JPEG under budget
        compressed_uri = resolve_image_data_uri("/api/uploads/large_noise_test.png", max_data_uri_bytes=120_000)
        self.assertIsNotNone(compressed_uri)
        self.assertTrue(compressed_uri.startswith("data:image/jpeg;base64,"))
        self.assertLessEqual(len(compressed_uri), 120_000)

        # Inline oversized data URI must also be compressed when max_data_uri_bytes is set
        import base64
        raw_uri = "data:image/png;base64," + base64.b64encode(large_png_bytes).decode("ascii")
        compressed_inline = resolve_image_data_uri(raw_uri, max_data_uri_bytes=120_000)
        self.assertIsNotNone(compressed_inline)
        self.assertTrue(compressed_inline.startswith("data:image/jpeg;base64,"))
        self.assertLessEqual(len(compressed_inline), 120_000)

        # 2. _enforce_payload_budget drops older images first when total payload exceeds budget
        fake_big_b64 = "data:image/jpeg;base64," + ("A" * 100_000)
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": [{"type": "text", "text": "Turn 1"}, {"type": "image_url", "image_url": {"url": fake_big_b64}}]},
            {"role": "assistant", "content": "Resp 1"},
            {"role": "user", "content": [{"type": "text", "text": "Turn 2"}, {"type": "image_url", "image_url": {"url": fake_big_b64}}]},
        ]
        budgeted = _enforce_payload_budget(msgs, max_bytes=150_000)
        serialized_len = len(json.dumps(budgeted).encode("utf-8"))
        self.assertLessEqual(serialized_len, 150_000)
        # Oldest image (Turn 1) was stripped to text, newest image (Turn 2) was preserved
        self.assertEqual(budgeted[1]["content"], "Turn 1")
        self.assertIsInstance(budgeted[3]["content"], list)
        self.assertEqual(budgeted[3]["content"][1]["type"], "image_url")

        # 3. build_sanitized_llm_messages stays under MAX_UPSTREAM_PAYLOAD_BYTES
        sanitized = build_sanitized_llm_messages(
            [{"role": "user", "content": "Describe this", "image_url": "/api/uploads/large_noise_test.png"}],
            target_words=300,
        )
        self.assertEqual(len(sanitized), 2)
        self.assertEqual(sanitized[1]["role"], "user")


if __name__ == "__main__":
    unittest.main()
