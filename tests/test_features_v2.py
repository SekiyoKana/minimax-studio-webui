"""Comprehensive unit and integration tests for v2 Studio features:
1. Standalone audio removal (Music3 / H3 TTS) while preserving Digital Human & joint audio.
2. Private mode 10Eros-Max 4-step workflows & restored normal 4-step Turbo LoRA presets.
3. Cross-platform Built-in ComfyUI status & resumable on-demand ModelManager.
4. Peering overhaul, LAN/Tailscale failover, HTTP Range streaming, and Android pairing boundary.
5. Multi-account strict content isolation & per-user storage/cache cleanup authorization.
6. Android discovery/pairing source contract & frontend design-system guardrails.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import re
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

import app.main as main_module
from app.accounts import AccountStore
from app.comfy_bootstrap import BuiltinComfyManager
from app.engine import ComfyUIH3Engine
from app.hardware import select_eros_tier
from app.jobs import JobManager, JobStore
from app.local_state import LocalStateStore
from app.model_manager import DISK_SAFETY_MARGIN_BYTES, ModelManager
from app.nodes import ComfyNodeConfig, NodeRegistry
from app.peering import PairingRateLimiter
from app.settings import Settings
from app.workflows import WorkflowRegistry, validate_workflow_config


class _FastHTTPServer(http.server.ThreadingHTTPServer):
    """Avoid socket.getfqdn() reverse-DNS stalls on macOS during server_bind."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class AudioRemovalAndWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project_root = Path(__file__).resolve().parents[1]

    def test_standalone_audio_files_and_presets_are_removed(self) -> None:
        removed_paths = (
            "app/music_prompts.py",
            "app/tts_prompts.py",
            "workflows/H3Studio_minimax_music3_int8_api.json",
            "workflows/H3Studio_minimax_h3_ref2va_fp8_tts_api.json",
            "patches/comfyui-music3-force-duration.patch",
            "deploy/comfyui-music3-python.conf",
        )
        for rel in removed_paths:
            self.assertFalse((self.project_root / rel).exists(), f"{rel} should be deleted")

        with tempfile.TemporaryDirectory() as temp:
            registry = WorkflowRegistry(Path(temp) / "config.db", self.project_root / "workflows")
            self.assertIsNone(registry.get("preset-music3"))
            self.assertIsNone(registry.get("preset-tts"))
            # Digital Human and joint audio-video workflows remain available
            self.assertIsNotNone(registry.get("preset-digital-human"))
            self.assertIsNotNone(registry.get("preset-fl2va-turbo-4step"))
            self.assertIsNotNone(registry.get("preset-ref2va-turbo-4step"))
            self.assertIsNotNone(registry.get("preset-fl2va-nsfw"))
            self.assertIsNotNone(registry.get("preset-ref2va-nsfw"))

        manifest = json.loads((self.project_root / "model-manifest.json").read_text(encoding="utf-8"))
        model_ids = {item["id"] for item in manifest["models"]}
        self.assertNotIn("music3-int8", model_ids)
        self.assertIn("audio-vae", model_ids)
        self.assertIn("turbo-lora-4step", model_ids)
        self.assertIn("ref2va-turbo-lora-4step", model_ids)
        self.assertIn("10eros-max-v1-hybrid-bf16", model_ids)
        self.assertIn("10eros-max-v1-hybrid-int8", model_ids)
        self.assertIn("10eros-max-beta5-w4a8-14gb", model_ids)

    def test_10eros_max_tier_selection_and_workflow_injection(self) -> None:
        self.assertEqual(select_eros_tier(49152, "auto"), "bf16")
        self.assertEqual(select_eros_tier(24576, "auto"), "int8")
        self.assertEqual(select_eros_tier(16384, "auto"), "w4a8-14gb")
        self.assertEqual(select_eros_tier(49152, "w4a8-14gb"), "w4a8-14gb")
        self.assertEqual(select_eros_tier(12288, "bf16"), "bf16")

        self.assertEqual(
            ComfyUIH3Engine.choose_eros_checkpoint(vram_mib=48000),
            "10Eros_Max_8stepTurbo_v1.0_hybrid.safetensors",
        )
        self.assertEqual(
            ComfyUIH3Engine.choose_eros_checkpoint(vram_mib=24576),
            "10Eros_Max_8stepTurbo_v1.0_hybrid-int8_HQ.safetensors",
        )
        self.assertEqual(
            ComfyUIH3Engine.choose_eros_checkpoint(vram_mib=16384),
            "10Eros_Max_h3_TURBO-hybrid_beta5_w4a8_14gb_optimized.safetensors",
        )
        # Falls back to whichever 10Eros checkpoint is already installed on remote ComfyUI
        self.assertEqual(
            ComfyUIH3Engine.choose_eros_checkpoint(
                vram_mib=48000,
                available_unets={"10Eros_Max_h3_TURBO-hybrid_beta5_w4a8_14gb_optimized.safetensors"},
            ),
            "10Eros_Max_h3_TURBO-hybrid_beta5_w4a8_14gb_optimized.safetensors",
        )

        mm = ModelManager(self.project_root / "model-manifest.json")
        job_low_vram = {
            "id": "eros-low",
            "request": {
                "model_variant": "fl2va-fp8",
                "execution_mode": "h3-nsfw",
                "prompt": "cinematic lighting",
                "width": 864,
                "height": 480,
                "num_frames": 124,
                "steps": 4,
                "seed": 42,
                "incognito": True,
            },
        }
        resolved = mm.resolve_for_job(job_low_vram, effective_vram_mib=16384, eros_tier="auto")
        resolved_ids = [m["id"] for m in resolved]
        self.assertIn("10eros-max-beta5-w4a8-14gb", resolved_ids)
        self.assertNotIn("fl2va-fp8", resolved_ids)
        self.assertEqual(
            job_low_vram["request"]["resolved_eros_unet"],
            "10Eros_Max_h3_TURBO-hybrid_beta5_w4a8_14gb_optimized.safetensors",
        )

        engine = ComfyUIH3Engine(Settings())
        built_fl = engine._build_workflow(job_low_vram, ["eros-low/01_image.png"])
        self.assertEqual(
            built_fl["127"]["inputs"]["unet_name"],
            "10Eros_Max_h3_TURBO-hybrid_beta5_w4a8_14gb_optimized.safetensors",
        )
        self.assertEqual(built_fl["124"]["inputs"]["steps"], 4)
        self.assertEqual(built_fl["136"]["class_type"], "MiniMaxH3ImageToVideo")

        job_ref = {
            "id": "eros-ref",
            "request": {
                "model_variant": "ref2va-fp8",
                "execution_mode": "h3-nsfw",
                "prompt": "multi reference scene",
                "width": 864,
                "height": 480,
                "num_frames": 124,
                "steps": 4,
                "seed": 99,
                "incognito": True,
                "references": [{"type": "image"}, {"type": "audio"}],
                "resolved_eros_unet": "10Eros_Max_8stepTurbo_v1.0_hybrid.safetensors",
            },
        }
        built_ref = engine._build_workflow(job_ref, ["eros-ref/01_image.png", "eros-ref/02_audio.wav"])
        self.assertEqual(
            built_ref["127"]["inputs"]["unet_name"],
            "10Eros_Max_8stepTurbo_v1.0_hybrid.safetensors",
        )
        self.assertEqual(built_ref["136"]["class_type"], "MiniMaxH3ReferenceToVideo")
        self.assertEqual(built_ref["136"]["inputs"]["ref_images.ref_image_0"], ["200", 0])
        self.assertEqual(built_ref["136"]["inputs"]["ref_audios.ref_audio_0"], ["201", 0])


class BuiltinComfyAndModelManagerTests(unittest.TestCase):
    def test_builtin_comfy_status_and_resumable_model_download(self) -> None:
        payload_bytes = b"H3_MODEL_WEIGHTS_" * 512
        payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
        range_requests: list[str] = []

        class RangeModelHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                range_header = self.headers.get("Range") or ""
                range_requests.append(range_header)
                if range_header.startswith("bytes="):
                    spec = range_header[len("bytes=") :]
                    start_s, end_s = spec.split("-", 1)
                    start = int(start_s)
                    end = int(end_s) if end_s else len(payload_bytes) - 1
                    end = min(end, len(payload_bytes) - 1)
                    chunk = payload_bytes[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload_bytes)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload_bytes)))
                self.end_headers()
                self.wfile.write(payload_bytes)

            def log_message(self, *args) -> None:
                pass

        server = _FastHTTPServer(("127.0.0.1", 0), RangeModelHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_port
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                bcm = BuiltinComfyManager(root / "data")
                status = bcm.status("")
                self.assertFalse(status["ready"])
                self.assertFalse(status["core_installed"])
                self.assertIn("hardware", status)

                manifest_path = root / "manifest.json"
                manifest_path.write_text(
                    json.dumps(
                        {
                            "models": [
                                {
                                    "id": "test-weight",
                                    "target": "diffusion_models/test_weight.safetensors",
                                    "size_bytes": len(payload_bytes),
                                    "sha256": payload_sha256,
                                    "sources": {
                                        "hf_mirror": f"http://127.0.0.1:{port}/test_weight.safetensors",
                                    },
                                }
                            ]
                        }
                    ),
                    encoding="utf-8",
                )
                mm = ModelManager(manifest_path)
                comfy_root = bcm.resolve_comfy_root("")
                part_path = comfy_root / "models" / "diffusion_models" / "test_weight.safetensors.part"
                part_path.parent.mkdir(parents=True, exist_ok=True)
                # Pre-seed partial download (first 2000 bytes) to verify HTTP Range resume
                part_path.write_bytes(payload_bytes[:2000])

                fake_usage = MagicMock(
                    total=500 * 1024**3,
                    used=100 * 1024**3,
                    free=DISK_SAFETY_MARGIN_BYTES + 50 * 1024**3,
                )
                with patch("app.model_manager.shutil.disk_usage", return_value=fake_usage):
                    paths = mm.ensure_models(comfy_root, [mm.get("test-weight")])

                self.assertEqual(len(paths), 1)
                self.assertTrue(paths[0].is_file())
                self.assertFalse(part_path.exists())
                self.assertEqual(paths[0].read_bytes(), payload_bytes)
                self.assertTrue(any(r == "bytes=2000-" for r in range_requests), range_requests)
                self.assertTrue(mm.status_all(comfy_root)[0]["installed"])

                self.assertTrue(mm.delete_model(comfy_root, "test-weight"))
                self.assertFalse(paths[0].exists())
                self.assertFalse(mm.status_all(comfy_root)[0]["installed"])
        finally:
            server.shutdown()
            server.server_close()


class MultiAccountAndPeeringRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.settings = Settings(root=self.root, desktop_mode=False, api_key="")
        self.settings.ensure_directories()
        self.db_path = self.settings.data_dir / "config.db"
        self.local_state = LocalStateStore(self.db_path)
        self.account_store = AccountStore(self.db_path)
        self.node_registry = NodeRegistry(self.db_path)
        self.workflow_registry = WorkflowRegistry(
            self.db_path, Path(__file__).resolve().parents[1] / "workflows"
        )
        self.store = JobStore(self.settings.jobs_dir)
        self.builtin_comfy = BuiltinComfyManager(self.settings.data_dir)
        self.model_manager = ModelManager(
            Path(__file__).resolve().parents[1] / "model-manifest.json"
        )
        self.pairing_limiter = PairingRateLimiter()
        self.manager = JobManager(self.store, lambda _node: object(), nodes=())

        self.patcher = patch.multiple(
            main_module,
            settings=self.settings,
            local_state=self.local_state,
            account_store=self.account_store,
            node_registry=self.node_registry,
            workflow_registry=self.workflow_registry,
            store=self.store,
            builtin_comfy=self.builtin_comfy,
            model_manager=self.model_manager,
            pairing_limiter=self.pairing_limiter,
            manager=self.manager,
        )
        self.patcher.start()
        self.sync_patch = patch.object(
            main_module, "synchronize_workflow", new=AsyncMock(return_value=[])
        )
        self.sync_patch.start()

    async def asyncTearDown(self) -> None:
        self.sync_patch.stop()
        self.patcher.stop()
        self.temp.cleanup()

    def _client(self, client_ip: str = "127.0.0.1") -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=main_module.app, client=(client_ip, 51234))
        return httpx.AsyncClient(transport=transport, base_url="http://testserver")

    def _seed_completed_job(
        self,
        job_id: str,
        owner_user_id: str,
        *,
        output_bytes: bytes = b"mp4-output-payload",
        cache_bytes: bytes = b"reference-upload-cache",
        incognito: bool = False,
    ) -> dict:
        out_file = self.settings.outputs_dir / f"{job_id}.mp4"
        out_file.write_bytes(output_bytes)
        sidecar = out_file.with_suffix(".json")
        sidecar.write_text("{}", encoding="utf-8")
        up_dir = self.settings.uploads_dir / job_id
        up_dir.mkdir(parents=True, exist_ok=True)
        up_file = up_dir / "01_image.png"
        up_file.write_bytes(cache_bytes)
        job = {
            "id": job_id,
            "owner_user_id": owner_user_id,
            "title": f"Job {job_id}",
            "status": "completed",
            "stage": "已完成",
            "progress": 100,
            "created_at": "2026-10-01T10:00:00+00:00",
            "updated_at": "2026-10-01T10:01:00+00:00",
            "completed_at": "2026-10-01T10:01:00+00:00",
            "result_path": str(out_file),
            "input_paths": [str(up_file)],
            "request": {
                "prompt": f"Prompt for {job_id}",
                "model_variant": "fl2va-fp8",
                "execution_mode": "native",
                "media_type": "video",
                "incognito": incognito,
                "references": [{"type": "image", "name": "01_image.png"}],
            },
        }
        self.store.create(job)
        return job

    async def test_multi_account_isolation_and_per_user_purge_authorization(self) -> None:
        async with (
            self._client() as guest_client,
            self._client() as alice_client,
            self._client() as bob_client,
        ):
            # Initial session is unauthenticated with 0 accounts
            init_sess = (await guest_client.get("/api/v1/accounts/session")).json()
            self.assertFalse(init_sess["authenticated"])
            self.assertEqual(init_sess["account_count"], 0)

            # Register Alice (first registered user becomes admin) and Bob (regular user)
            reg_alice = await alice_client.post(
                "/api/v1/accounts/register",
                json={"username": "alice", "password": "alice-password"},
            )
            self.assertEqual(reg_alice.status_code, 201, reg_alice.text)
            alice = reg_alice.json()["user"]
            self.assertTrue(alice["is_admin"])

            reg_bob = await bob_client.post(
                "/api/v1/accounts/register",
                json={"username": "bob", "password": "bob-password"},
            )
            self.assertEqual(reg_bob.status_code, 201, reg_bob.text)
            bob = reg_bob.json()["user"]
            self.assertFalse(bob["is_admin"])

            # Duplicate registration rejected
            dup = await guest_client.post(
                "/api/v1/accounts/register",
                json={"username": "ALICE", "password": "another-password"},
            )
            self.assertEqual(dup.status_code, 422)

            # Seed jobs for unassigned guest (""), Alice, and Bob
            self._seed_completed_job("job-guest", "", output_bytes=b"G" * 100, cache_bytes=b"g" * 40)
            self._seed_completed_job("job-alice", alice["id"], output_bytes=b"A" * 200, cache_bytes=b"a" * 80)
            self._seed_completed_job("job-bob", bob["id"], output_bytes=b"B" * 300, cache_bytes=b"b" * 120)

            # Verify public unassigned resources are visible to everyone while user-owned items stay private
            guest_jobs = (await guest_client.get("/api/v1/generations")).json()["data"]
            alice_jobs = (await alice_client.get("/api/v1/generations")).json()["data"]
            bob_jobs = (await bob_client.get("/api/v1/generations")).json()["data"]
            self.assertEqual([j["id"] for j in guest_jobs], ["job-guest"])
            self.assertEqual({j["id"] for j in alice_jobs}, {"job-alice", "job-guest"})
            self.assertEqual({j["id"] for j in bob_jobs}, {"job-bob", "job-guest"})

            # Cross-account direct access (detail, result, delete) must return 404,
            # while unassigned public jobs remain accessible to signed-in users too.
            self.assertEqual((await bob_client.get("/api/v1/generations/job-alice")).status_code, 404)
            self.assertEqual((await bob_client.get("/api/v1/generations/job-alice/result")).status_code, 404)
            self.assertEqual((await bob_client.delete("/api/v1/generations/job-alice")).status_code, 404)
            self.assertEqual((await guest_client.get("/api/v1/generations/job-alice")).status_code, 404)
            self.assertEqual((await alice_client.get("/api/v1/generations/job-guest")).status_code, 200)
            self.assertEqual((await bob_client.get("/api/v1/generations/job-guest/result")).status_code, 200)

            # Public folders are visible to everyone; user-created folders stay private to their owner
            f_public = await guest_client.post("/api/v1/asset-folders", json={"name": "Public Library"})
            self.assertEqual(f_public.status_code, 201)
            f_alice = await alice_client.post("/api/v1/asset-folders", json={"name": "Alice Shots"})
            self.assertEqual(f_alice.status_code, 201)
            self.assertEqual(
                {f["name"] for f in (await alice_client.get("/api/v1/asset-folders")).json()["data"]},
                {"Public Library", "Alice Shots"},
            )
            self.assertEqual(
                [f["name"] for f in (await bob_client.get("/api/v1/asset-folders")).json()["data"]],
                ["Public Library"],
            )
            self.assertEqual(
                [f["name"] for f in (await guest_client.get("/api/v1/asset-folders")).json()["data"]],
                ["Public Library"],
            )

            # Custom workflows are isolated per account (presets remain shared)
            wf_payload = {
                "name": "Alice Private Flow",
                "workflow_json": {
                    "1": {"class_type": "CLIPTextEncode", "inputs": {"text": "hi"}},
                    "2": {"class_type": "SaveVideo", "inputs": {"video": ["1", 0], "filename_prefix": "out"}},
                },
                "field_mappings": {"prompt": {"node_id": "1", "input": "text"}},
                "reference_mappings": [],
                "static_inputs": {},
                "result_node_id": "2",
                "media_type": "video",
                "target_node_ids": ["local"],
                "visible_in_composer": True,
            }
            wf_created = await alice_client.post("/api/v1/workflows", json=wf_payload)
            self.assertEqual(wf_created.status_code, 201, wf_created.text)
            wf_id = wf_created.json()["id"]
            bob_wfs = (await bob_client.get("/api/v1/workflows")).json()["data"]
            self.assertFalse(any(w["id"] == wf_id for w in bob_wfs))

            # Peering exports ONLY unassigned ("") jobs; logged-in accounts' files stay private
            self.local_state.update_desktop_settings(sharing_enabled=True)
            self.local_state.upsert_peer(
                device_id="peer-box",
                name="Peer Box",
                base_url="http://192.168.1.50:38193",
                access_token="out-tok",
                inbound_token="in-tok",
            )
            exported_assets = await guest_client.get(
                "/api/v1/peering/export/assets",
                headers={"Authorization": "Bearer in-tok"},
            )
            self.assertEqual(exported_assets.status_code, 200)
            self.assertEqual([item["id"] for item in exported_assets.json()["data"]], ["job-guest"])

            # Storage summary displays per-user output & upload cache sizes
            summary_for_bob = (await bob_client.get("/api/v1/assets/storage-summary")).json()
            buckets = {b["user_id"]: b for b in summary_for_bob["users"]}
            self.assertIn("", buckets)
            self.assertIn(alice["id"], buckets)
            self.assertIn(bob["id"], buckets)
            self.assertGreaterEqual(buckets[""]["output_bytes"], 100)
            self.assertEqual(buckets[""]["cache_bytes"], 40)
            self.assertGreaterEqual(buckets[alice["id"]]["output_bytes"], 200)
            self.assertEqual(buckets[alice["id"]]["cache_bytes"], 80)
            self.assertTrue(buckets[alice["id"]]["requires_password"])
            self.assertFalse(buckets[bob["id"]]["requires_password"])
            self.assertFalse(buckets[""]["requires_password"])

            # Bob cannot purge Alice's files without Alice's (or Admin's) password
            denied = await bob_client.post(
                "/api/v1/assets/users/purge",
                json={"user_id": alice["id"], "scope": "all"},
            )
            self.assertEqual(denied.status_code, 403)

            wrong_pw = await bob_client.post(
                "/api/v1/assets/users/purge",
                json={"user_id": alice["id"], "scope": "all", "password": "wrong-password"},
            )
            self.assertEqual(wrong_pw.status_code, 403)

            # Bob cleans his own cache first (no password required)
            bob_cache_purge = await bob_client.post(
                "/api/v1/assets/users/purge",
                json={"user_id": bob["id"], "scope": "cache"},
            )
            self.assertEqual(bob_cache_purge.status_code, 200)
            self.assertEqual(bob_cache_purge.json()["freed_cache_bytes"], 120)
            # Bob's output job still exists!
            self.assertEqual((await bob_client.get("/api/v1/generations/job-bob")).status_code, 200)

            # Bob purges Alice's artifacts by providing Alice's password
            alice_purged = await bob_client.post(
                "/api/v1/assets/users/purge",
                json={"user_id": alice["id"], "scope": "all", "password": "alice-password"},
            )
            self.assertEqual(alice_purged.status_code, 200)
            self.assertEqual(alice_purged.json()["deleted_outputs"], 1)
            self.assertEqual(alice_purged.json()["cleared_caches"], 1)
            self.assertFalse((self.settings.outputs_dir / "job-alice.mp4").exists())
            # Guest and Bob output files remain untouched
            self.assertTrue((self.settings.outputs_dir / "job-guest.mp4").exists())
            self.assertTrue((self.settings.outputs_dir / "job-bob.mp4").exists())

            # Logout clears Bob's session so Bob returns to unassigned view
            await bob_client.post("/api/v1/accounts/logout")
            after_logout = (await bob_client.get("/api/v1/generations")).json()["data"]
            self.assertEqual([j["id"] for j in after_logout], ["job-guest"])

    async def test_android_discovery_pairing_rate_limit_and_desktop_boundary(self) -> None:
        self.settings = Settings(root=self.root, desktop_mode=True, api_key="secret-desktop-key")
        with patch.object(main_module, "settings", self.settings):
            # 1. Remote Tailscale Android client probing /api/v1/peering/discover when sharing is OFF
            async with self._client("100.88.10.25") as android:
                disc_off = await android.get("/api/v1/peering/discover")
                self.assertEqual(disc_off.status_code, 200)
                self.assertFalse(disc_off.json()["sharing_enabled"])
                self.assertFalse(disc_off.json()["paired"])
                self.assertEqual(disc_off.json()["addresses"], [])

                # Desktop boundary blocks unpaired remote access to main page & APIs
                blocked_root = await android.get("/")
                self.assertEqual(blocked_root.status_code, 403)

                # Pairing rejected while sharing_enabled is False
                pair_off = await android.post(
                    "/api/v1/peering/pair-client",
                    json={"device_id": "android-pixel", "device_name": "Pixel 9", "code": "000000"},
                )
                self.assertEqual(pair_off.status_code, 403)

                # Enable sharing on host
                self.local_state.update_desktop_settings(sharing_enabled=True)

                # Rate limiter blocks brute-force after 6 failed attempts
                for _ in range(6):
                    bad = await android.post(
                        "/api/v1/peering/pair-client",
                        json={"device_id": "android-pixel", "device_name": "Pixel 9", "code": "999999"},
                    )
                    self.assertEqual(bad.status_code, 401)
                throttled = await android.post(
                    "/api/v1/peering/pair-client",
                    json={"device_id": "android-pixel", "device_name": "Pixel 9", "code": "999999"},
                )
                self.assertEqual(throttled.status_code, 429)

            # 2. Pair a second LAN Android phone with the valid 6-digit pairing code
            valid_code = str(self.local_state.pairing_code())
            async with self._client("192.168.1.88") as phone:
                paired_resp = await phone.post(
                    "/api/v1/peering/pair-client",
                    json={"device_id": "android-galaxy", "device_name": "Galaxy S25", "code": valid_code},
                )
                self.assertEqual(paired_resp.status_code, 200, paired_resp.text)
                paired_data = paired_resp.json()
                self.assertTrue(paired_data["paired"])
                peer_token = paired_data["access_token"]
                self.assertTrue(peer_token)

                # Replay of the exact same 6-digit code in the same TOTP window is rejected
                replay = await phone.post(
                    "/api/v1/peering/pair-client",
                    json={"device_id": "android-replay", "device_name": "Replay", "code": valid_code},
                )
                self.assertEqual(replay.status_code, 401)

                # Discover reports paired=True
                disc_on = await phone.get(
                    "/api/v1/peering/discover",
                    headers={"Authorization": f"Bearer {peer_token}"},
                )
                self.assertEqual(disc_on.status_code, 200)
                self.assertTrue(disc_on.json()["sharing_enabled"])
                self.assertTrue(disc_on.json()["paired"])

                # Paired phone (carrying h3_peer_token cookie set by pair-client) passes desktop_network_boundary AND authorize()!
                home_ok = await phone.get("/")
                self.assertEqual(home_ok.status_code, 200)
                sess_ok = await phone.get("/api/v1/accounts/session")
                self.assertEqual(sess_ok.status_code, 200)

                # Turning sharing OFF on host immediately revokes remote access even with token!
                self.local_state.update_desktop_settings(sharing_enabled=False)
                home_revoked = await phone.get("/")
                self.assertEqual(home_revoked.status_code, 403)
                disc_disabled = await phone.get(
                    "/api/v1/peering/discover",
                    headers={"Authorization": f"Bearer {peer_token}"},
                )
                self.assertFalse(disc_disabled.json()["sharing_enabled"])
                self.assertFalse(disc_disabled.json()["paired"])

    async def test_connect_peer_preserves_tailscale_url_and_export_supports_http_range(self) -> None:
        self.local_state.update_desktop_settings(sharing_enabled=True)
        fake_pair_response = MagicMock(status_code=200)
        fake_pair_response.json.return_value = {
            "device_id": "remote-workstation",
            "machine_name": "Remote GPU Box",
            # Remote workstation reports its own LAN IP as primary `address`, which is NOT reachable across Tailscale
            "address": "http://192.168.88.10:38193",
            "addresses": ["http://192.168.88.10:38193", "http://100.90.1.2:38193"],
            "access_token": "remote-access-token",
            "records_key": "12345678",
        }
        mock_http = AsyncMock()
        mock_http.__aenter__.return_value = mock_http
        mock_http.post.return_value = fake_pair_response

        async with self._client() as client:
            with patch("app.main.httpx.AsyncClient", return_value=mock_http):
                res = await client.post(
                    "/api/v1/peering/connect",
                    json={"address": "http://100.90.1.2:38193", "code": "123456"},
                )
            self.assertEqual(res.status_code, 200, res.text)
            saved_peer = self.local_state.peer("remote-workstation", include_secrets=True)
            # Primary base_url MUST stay the proven-reachable Tailscale address!
            self.assertEqual(saved_peer["base_url"], "http://100.90.1.2:38193")
            self.assertIn("http://192.168.88.10:38193", saved_peer["alternate_urls"])

            # Verify HTTP Range 206 streaming on exported peer assets
            self.local_state.upsert_peer(
                device_id="range-reader",
                name="Range Reader",
                base_url="http://192.168.1.99:38193",
                access_token="out-r",
                inbound_token="range-inbound-token",
            )
            self._seed_completed_job("range-job", "", output_bytes=b"0123456789ABCDEF")
            range_resp = await client.get(
                "/api/v1/peering/export/assets/range-job/result",
                headers={
                    "Authorization": "Bearer range-inbound-token",
                    "Range": "bytes=4-9",
                },
            )
            self.assertEqual(range_resp.status_code, 206)
            self.assertEqual(range_resp.headers.get("content-range"), "bytes 4-9/16")
            self.assertEqual(range_resp.content, b"456789")

    async def test_models_endpoint_hides_private_models_outside_incognito(self) -> None:
        async with self._client() as client:
            normal = (await client.get("/api/v1/models")).json()
            normal_ids = {m["id"] for m in normal["data"]}
            self.assertIn("fl2va-fp8", normal_ids)
            self.assertNotIn("10eros-max-v1-hybrid-int8", normal_ids)

            blocked_dl = await client.post("/api/v1/models/10eros-max-v1-hybrid-int8/download")
            self.assertEqual(blocked_dl.status_code, 403)

            incognito = (
                await client.get(
                    "/api/v1/models",
                    headers={"X-H3-Incognito-Code": self.settings.incognito_code},
                )
            ).json()
            incognito_ids = {m["id"] for m in incognito["data"]}
            self.assertIn("10eros-max-v1-hybrid-bf16", incognito_ids)
            self.assertIn("10eros-max-v1-hybrid-int8", incognito_ids)
            self.assertIn("10eros-max-beta5-w4a8-14gb", incognito_ids)

    def test_signed_in_account_generation_creates_user_output_subdirectory(self) -> None:
        from app.engine import ComfyUIUpscaleEngine, FakeEngine

        owner_uid = "user-78100808bfc100f8"
        user_output_dir = self.settings.outputs_dir / owner_uid
        self.assertFalse(user_output_dir.exists())

        comfy_engine = ComfyUIH3Engine(self.settings, workflow_registry=self.workflow_registry)
        job_http = {
            "id": "d33b09b7acf758f8",
            "owner_user_id": owner_uid,
            "output_stem": "远程登录测试_20261221_055320_417",
            "request": {
                "prompt": "first and last frame 4-step test",
                "media_type": "video",
                "workflow_id": "preset-fl2va-turbo-4step",
            },
        }
        history = {
            "status": {"completed": True, "status_str": "success"},
            "outputs": {
                "92": {
                    "videos": [
                        {
                            "filename": "MiniMax_H3_FL2VA_FP8_Turbo_4Step_00001_.mp4",
                            "subfolder": "video",
                            "type": "output",
                        }
                    ]
                }
            },
        }

        class _FakeStreamResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def raise_for_status(self) -> None:
                return None

            def iter_bytes(self):
                yield b"\x00\x00\x00\x18ftypmp42-streamed-mp4-payload"

        mock_client = MagicMock()
        mock_client.stream.return_value = _FakeStreamResponse()

        saved_http = comfy_engine._copy_result(job_http, history, client=mock_client)
        self.assertTrue(user_output_dir.is_dir())
        self.assertEqual(saved_http, user_output_dir / "远程登录测试_20261221_055320_417.mp4")
        self.assertTrue(saved_http.is_file())
        self.assertTrue(saved_http.with_suffix(".json").is_file())
        self.assertEqual(saved_http.read_bytes(), b"\x00\x00\x00\x18ftypmp42-streamed-mp4-payload")

        # Also verify local-copy path (client=None), upscale path, and FakeEngine for brand-new user dirs
        owner_uid_2 = "user-a1b2c3d4e5f60718"
        comfy_video_dir = self.settings.comfy_output_dir / "video"
        comfy_video_dir.mkdir(parents=True, exist_ok=True)
        local_comfy_mp4 = comfy_video_dir / "MiniMax_H3_FL2VA_FP8_Turbo_4Step_00002_.mp4"
        local_comfy_mp4.write_bytes(b"local-comfy-mp4")
        job_local = {
            **job_http,
            "id": "job-local-copy",
            "owner_user_id": owner_uid_2,
            "output_stem": "本地拷贝测试",
        }
        history_local = {
            "status": {"completed": True, "status_str": "success"},
            "outputs": {
                "92": {
                    "videos": [
                        {
                            "filename": local_comfy_mp4.name,
                            "subfolder": "video",
                            "type": "output",
                        }
                    ]
                }
            },
        }
        saved_local = comfy_engine._copy_result(job_local, history_local, client=None)
        self.assertEqual(saved_local, self.settings.outputs_dir / owner_uid_2 / "本地拷贝测试.mp4")
        self.assertEqual(saved_local.read_bytes(), b"local-comfy-mp4")

        owner_uid_3 = "user-1122334455667788"
        upscale_engine = ComfyUIUpscaleEngine(self.settings, workflow_registry=self.workflow_registry)
        upscale_job = {
            "id": "job-upscale-user",
            "owner_user_id": owner_uid_3,
            "output_stem": "超分账号测试",
            "request": {"task_type": "upscale", "media_type": "video"},
        }
        saved_upscale = upscale_engine._copy_upscale_result(upscale_job, history, client=mock_client)
        self.assertEqual(saved_upscale, self.settings.outputs_dir / owner_uid_3 / "超分账号测试.mp4")
        self.assertTrue(saved_upscale.is_file())

        owner_uid_4 = "user-9988776655443322"
        src_img = self.settings.data_dir / "ref.jpg"
        src_img.write_bytes(b"fake-jpeg")
        fake_engine = FakeEngine(self.settings)
        saved_fake = fake_engine.generate(
            {
                "id": "job-fake-user",
                "owner_user_id": owner_uid_4,
                "output_stem": "模拟引擎测试",
                "input_paths": [str(src_img)],
                "request": {"media_type": "image"},
            },
            lambda *_: None,
            lambda: False,
        )
        self.assertEqual(saved_fake, self.settings.outputs_dir / owner_uid_4 / "模拟引擎测试.jpg")
        self.assertEqual(saved_fake.read_bytes(), b"fake-jpeg")


class AndroidAndFrontendGuardrailTests(unittest.TestCase):
    def test_android_auto_discovery_and_pairing_contract(self) -> None:
        root = Path(__file__).resolve().parents[1]
        manifest = (root / "android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
        discovery_java = (
            root / "android/app/src/main/java/ai/minimax/h3studio/StudioDiscovery.java"
        ).read_text(encoding="utf-8")
        main_java = (
            root / "android/app/src/main/java/ai/minimax/h3studio/MainActivity.java"
        ).read_text(encoding="utf-8")

        self.assertIn("CHANGE_WIFI_MULTICAST_STATE", manifest)
        self.assertIn("ACCESS_WIFI_STATE", manifest)
        self.assertIn("/api/v1/peering/discover", discovery_java)
        self.assertIn("/api/v1/peering/pair-client", discovery_java)
        self.assertIn("sharing_enabled", discovery_java)
        self.assertIn("38194", discovery_java)
        self.assertIn("isTailscaleHost", discovery_java)
        self.assertIn('"h3_peer_token"', main_java)
        self.assertIn("startDiscovery(true)", main_java)

    def test_frontend_multi_account_and_design_token_guardrails(self) -> None:
        root = Path(__file__).resolve().parents[1]
        index = (root / "static/index.html").read_text(encoding="utf-8")
        app_js = (root / "static/app.js").read_text(encoding="utf-8")
        design_css = (root / "static/design.css").read_text(encoding="utf-8")

        self.assertNotIn("sessionStorage", app_js)
        self.assertIn('id="accountGateModal"', index)
        self.assertIn('id="openAccountGate"', index)
        self.assertIn('id="userStorageSection"', index)
        self.assertIn('id="userPurgeAuthModal"', index)
        self.assertIn('id="erosModelTier"', index)
        self.assertIn('"/api/v1/accounts/session"', app_js)
        self.assertIn('"/api/v1/assets/storage-summary"', app_js)
        self.assertIn('"/api/v1/assets/users/purge"', app_js)
        self.assertIn('"h3-account-gate-prompted"', app_js)
        self.assertIn("function setLocale(", app_js)
        self.assertNotIn("window.location.reload()", app_js)

        # Check new component CSS block at the bottom of static/design.css obeys AGENT.md Section 15
        self.assertIn(".account-pill-button", design_css)
        new_css_section = design_css.split(".account-pill-button", 1)[1]
        self.assertIsNone(
            re.search(r"#[0-9a-fA-F]{3,8}\b", new_css_section),
            "New CSS rules in design.css must use semantic tokens instead of hardcoded hex colors",
        )
        font_sizes = re.findall(r"font-size:\s*([^;]+);", new_css_section)
        self.assertTrue(font_sizes)
        for val in font_sizes:
            self.assertTrue(
                val.strip().startswith("var(--text-"),
                f"New CSS rules in design.css must only use var(--text-*) typography tokens, got: {val}",
            )


if __name__ == "__main__":
    unittest.main()
