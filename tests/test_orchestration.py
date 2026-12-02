"""Parsing, validation, planning and rendering of .orch agent-orchestration graphs."""
import unittest

from qnb import orchestration as orch, orchtools

SUPPORT = "\n".join([
    "# 고객 문의",
    "orchestration Support",
    '  cache tone = "세 문장 이내"',
    "  input ticket : text",
    '  route triage = "버그인지 제안인지" -> bug, idea',
    '  prompt diagnose = "원인"',
    '  web research = "사례"',
    '  database log = "저장"',
    '  prompt pitch = "답"',
    "  function sign = python agents/s.py:sign",
    "  output show : markdown",
    "  # 그룹",
    '  group Careful { diagnose, pitch } = "단정 금지"',
    "",
    "  flow handle",
    "    ticket -> triage",
    "    triage.bug -> diagnose -> sign",
    "    # 제안",
    "    triage.idea -> research, log",
    "",
    "    research, log -> pitch -> sign",
    "    sign -> show",
])


def parse(src):
    good, errors = orchtools.parse_file(src)
    return good, errors


class ParseTests(unittest.TestCase):
    def test_nodes_flows_groups_and_caches(self):
        good, errors = parse(SUPPORT)
        self.assertEqual(errors, [])
        o = good["Support"]
        self.assertEqual(list(o.nodes), ["ticket", "triage", "diagnose", "research", "log", "pitch", "sign", "show"])
        self.assertEqual(o.nodes["triage"].ports, ["bug", "idea"])
        self.assertTrue(o.nodes["triage"].by_agent)
        self.assertFalse(o.nodes["sign"].by_agent)
        self.assertEqual(o.nodes["sign"].python, {"path": "/agents/s.py", "function": "sign"})
        self.assertEqual(o.groups["Careful"].members, ["diagnose", "pitch"])
        self.assertEqual(o.groups["Careful"].preprompt, "단정 금지")
        self.assertEqual(o.caches["tone"].source, {"value": "세 문장 이내"})
        f = o.flows["handle"]
        self.assertIn(("triage", "bug", "diagnose"), f.edges)
        self.assertIn(("research", None, "pitch"), f.edges)
        self.assertIn(("log", None, "pitch"), f.edges)
        self.assertEqual(len(f.edges), 9)

    def test_render_round_trips_and_keeps_comments(self):
        o = parse(SUPPORT)[0]["Support"]
        self.assertEqual(o.render(), SUPPORT.split("\n", 1)[1])

    def test_route_python_and_tool_nodes(self):
        src = "\n".join([
            "orchestration T",
            "  input path : text",
            "  route big = python agents/r.py:size -> small, large",
            "  tool ls = qnb_list_files(path = input)",
            "  output out : json",
            "  flow go",
            "    path -> ls -> big",
            "    big.small, big.large -> out",
        ])
        good, errors = parse(src)
        self.assertEqual(errors, [])
        o = good["T"]
        self.assertFalse(o.nodes["big"].by_agent)
        self.assertEqual(o.nodes["ls"].tool["tool"], "qnb_list_files")
        self.assertIn(("big", "large", "out"), o.flows["go"].edges)

    def test_validation_errors_name_the_line(self):
        cases = [
            ("  prompt a = \"x\"\n  flow f\n    a -> nope", "nope"),
            ('  route r = "x" -> only', "출구"),
            ('  prompt a = "x"\n  prompt b = "y"\n  flow f\n    a -> b\n    b -> a', "순환"),
            ('  prompt a = "x"\n  input i : text\n  flow f\n    a -> i', "입력"),
            ('  prompt a = "x"\n  prompt b = "y"\n  flow f\n    a.yes -> b', "출구"),
            ('  prompt a = "x"\n  prompt a = "y"', "이미 쓰인"),
            ('  group G { ghost }', "ghost"),
            ('  bogus x', ""),
        ]
        for body, needle in cases:
            good, errors = parse("orchestration X\n" + body)
            self.assertEqual(good, {}, body)
            self.assertTrue(errors and errors[0]["line"] >= 2, (body, errors))
            self.assertIn(needle, errors[0]["error"], body)

    def test_one_bad_block_does_not_hide_the_others(self):
        src = SUPPORT + "\n\norchestration Broken\n  route r = \"x\" -> one\n"
        good, errors = parse(src)
        self.assertEqual(set(good), {"Support"})
        self.assertEqual(errors[0]["orchestration"], "Broken")
        self.assertEqual(errors[0]["line"], len(SUPPORT.split("\n")) + 3)

    def test_categorical_syntax_is_gone(self):
        good, errors = parse("orchestration X\n  type A\n  agent f : A -> A = const 1\n")
        self.assertEqual(good, {})
        self.assertTrue(errors)


class PlanTests(unittest.TestCase):
    def test_stages_performers_and_ports(self):
        o = parse(SUPPORT)[0]["Support"]
        steps = {s["node"]: s for s in orch.plan(o, o.flows["handle"], detail=True)}
        self.assertEqual(steps["ticket"]["stage"], 1)
        self.assertEqual(steps["triage"]["performer"], "agent")
        self.assertEqual(steps["triage"]["outputs"], {"bug": ["diagnose"], "idea": ["research", "log"]})
        self.assertEqual(steps["research"]["stage"], steps["log"]["stage"])
        self.assertEqual(steps["pitch"]["after"], ["research", "log"])
        self.assertEqual(steps["pitch"]["preprompts"], ["단정 금지"])
        self.assertEqual(steps["sign"]["performer"], "server")
        self.assertEqual(steps["show"]["stage"], max(s["stage"] for s in steps.values()))
        lines = orchtools.plan_lines(o, o.flows["handle"])
        self.assertTrue(any("★route triage" in l and "bug: diagnose" in l for l in lines))

    def test_json_for_the_graph_editor(self):
        o = parse(SUPPORT)[0]["Support"]
        data = orch.to_json(o)
        nodes = {n["name"]: n for n in data["nodes"]}
        self.assertEqual(nodes["triage"]["ports"], ["bug", "idea"])
        self.assertEqual(nodes["pitch"]["groups"], ["Careful"])
        self.assertEqual(data["flows"][0]["edges"][0], {"from": "ticket", "port": None, "to": "triage"})
        self.assertEqual(data["groups"][0]["preprompt"], "단정 금지")


class RouteChoiceTests(unittest.TestCase):
    def test_route_results(self):
        node = orch.parse_node("route", 'r = "x" -> a, b', 1)
        self.assertEqual(orch.route_choice(node, "v", "a"), ("a", "v"))
        self.assertEqual(orch.route_choice(node, "v", {"port": "b", "value": 2}), ("b", 2))
        with self.assertRaises(orch.OrchestrationError):
            orch.route_choice(node, "v", "c")


if __name__ == "__main__":
    unittest.main()
