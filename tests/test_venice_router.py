import importlib.util
import os
import tempfile
import unittest

ROUTER_PATH = os.path.join(os.path.dirname(__file__), "..", "bin", "venice-model-router.py")
spec = importlib.util.spec_from_file_location("venice_model_router", ROUTER_PATH)
router = importlib.util.module_from_spec(spec)
spec.loader.exec_module(router)

SAMPLE_MODELS = [
    {
        "id": "deepseek-v4-1-flash-1017-uncensored",
        "model_spec": {
            "availableContextTokens": 1000000,
            "traits": ["app_default", "default", "function_calling_default"],
            "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
            "pricing": {"input": {"usd": 0.33}, "output": {"usd": 1.32}},
        },
    },
    {
        "id": "qwen-4-35b-a3b",
        "model_spec": {
            "availableContextTokens": 500000,
            "traits": [],
            "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
            "pricing": {"input": {"usd": 0.04}, "output": {"usd": 0.30}},
        },
    },
    {
        "id": "qwen-3-8-27b",
        "model_spec": {
            "availableContextTokens": 262144,
            "traits": ["default_vision"],
            "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
            "pricing": {"input": {"usd": 0.45}, "output": {"usd": 3.20}},
        },
    },
    {
        "id": "deepseek-v4-pro-0813",
        "model_spec": {
            "availableContextTokens": 1000000,
            "traits": ["default_code"],
            "capabilities": {"supportsFunctionCalling": True, "supportsVision": False, "supportsReasoning": True},
            "pricing": {"input": {"usd": 1.65}, "output": {"usd": 4.95}},
        },
    },
    {
        "id": "e2ee-glm-5-3-flash",
        "model_spec": {
            "availableContextTokens": 1000000,
            "traits": [],
            "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
            "pricing": {"input": {"usd": 0.16}, "output": {"usd": 0.54}},
        },
    },
    {
        "id": "offline-broken-model",
        "model_spec": {
            "offline": True,
            "availableContextTokens": 2000000,
            "traits": ["function_calling_default"],
            "capabilities": {"supportsFunctionCalling": True, "supportsVision": True, "supportsReasoning": True},
            "pricing": {"input": {"usd": 0.01}, "output": {"usd": 0.01}},
        },
    },
]


class TestVeniceRouter(unittest.TestCase):
    def test_five_role_selection_and_gates(self):
        roles = router.score_and_select_roles(SAMPLE_MODELS)
        self.assertEqual(roles["main_agent"]["primary"], "deepseek-v4-1-flash-1017-uncensored")
        self.assertEqual(roles["fast_ops"]["primary"], "qwen-4-35b-a3b")
        self.assertEqual(roles["vision_camera"]["primary"], "qwen-3-8-27b")
        self.assertEqual(roles["deep_sre"]["primary"], "deepseek-v4-pro-0813")
        self.assertEqual(roles["e2ee_private"]["primary"], "e2ee-glm-5-3-flash")
        for rname, rinfo in roles.items():
            self.assertNotEqual(rinfo["primary"], "offline-broken-model", f"Offline model leaked into {rname}")

    def test_resolve_role_chain_and_load(self):
        doc = router.build_routing_document(SAMPLE_MODELS, source="unit_test")
        chain = router.resolve_role_model("main_agent", doc)
        self.assertEqual(chain[0], "deepseek-v4-1-flash-1017-uncensored")
        self.assertEqual(len(chain), len(set(chain)))

        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "routing.json")
            with open(p, "w", encoding="utf-8") as f:
                import json
                json.dump(doc, f)
            loaded = router.load_routing_config(p)
            self.assertEqual(loaded["catalog_count"], len(SAMPLE_MODELS))


if __name__ == "__main__":
    unittest.main()
