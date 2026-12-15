"""Offline boundary checks for the resource and model budgets."""
import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch, MagicMock

import app
import eco_limits as limits
import provider_api
import team_flow
import team_project


class CapacityTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ))
        for name in tuple(os.environ):
            if name.startswith("ECONEXO2_"):
                del os.environ[name]
        stack.enter_context(patch.dict(limits._catalogue, {}, clear=True))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("Offline only")))
        self.memory = stack.enter_context(patch.object(limits, "available_memory", return_value=4096*limits.MIB))
        self.disk = stack.enter_context(patch.object(limits, "disk_free", return_value=8192*limits.MIB))

    def test_resources(self):
        self.assertEqual(limits.inputs()["count"], 128)
        self.assertEqual(limits.project_bytes(), 256*limits.MIB)
        self.assertEqual(limits.project_bytes(True), 128*limits.MIB)
        self.memory.return_value = 128*limits.MIB
        self.assertEqual(limits.inputs()["bytes"], 4*limits.MIB)
        self.assertEqual(limits.inputs()["count"], 32)
        self.assertEqual(limits.plan(), (10,12,10))
        self.disk.return_value = 8*limits.MIB
        self.assertEqual(limits.inputs()["bytes"], limits.MIB)
        self.assertEqual(limits.project_bytes(), 2*limits.MIB)

    def test_big_plan_and_independent_review(self):
        jobs = [dict(id="j"+str(n),slot=0,kind="work",task="preparar",
                     after=[],files=[f"d{n}/{k}.txt" for k in range(13)]) for n in range(11)]
        jobs.append(dict(id="review",slot=1,kind="review",task="revisar",
                         after=[job["id"] for job in jobs],files=[]))
        plan = dict(summary="plan",jobs=jobs)
        self.assertEqual(len(team_flow.parse_plan(plan,2)[1]),12)
        for option, value in [("PLAN_JOBS","11"),("JOB_DEPS","10"),("JOB_PATHS","12")]:
            with patch.dict(os.environ, {"ECONEXO2_"+option:value}), self.assertRaises(ValueError):
                team_flow.parse_plan(plan,2)
        jobs[-1]["slot"]=0
        with self.assertRaises(ValueError):
            team_flow.parse_plan(plan,2)
        jobs[-1]["slot"]=1
        jobs[0]["files"][0]="../fuera.txt"
        with self.assertRaises(ValueError):
            team_flow.parse_plan(plan,2)

    def test_streamed_brief_and_many_attachments(self):
        with tempfile.TemporaryDirectory() as root, ExitStack() as stack:
            brief="áé"*30000
            docs=[dict(name=f"x{i}.txt",content="ñ"*50001) for i in range(20)]
            data=dict(brief=brief,attachments=docs,workspace=root,agents=[dict(engine="codex",role="Plan")])
            payload=json.dumps(data,ensure_ascii=False).encode()
            parsed=app.read_run(io.BytesIO(payload),len(payload),stack,Path(root))
            with patch.object(app,"command"):
                self.assertEqual(app.parse_run(parsed)[0],brief)
                with self.assertRaises(ValueError):
                    app.parse_run(dict(parsed,brief=brief+"x"))
            validated=team_project.validate_attachments(parsed["attachments"])
            self.assertEqual(len(validated),20)
            for doc in validated:
                self.assertEqual(team_project.text_page(doc["content"],50000)["text"],"ñ")

    def test_aggregate_and_count(self):
        with patch.dict(os.environ,ECONEXO2_ATTACHMENTS_MIB="1",ECONEXO2_ATTACHMENTS="2"):
            docs=[dict(name=f"{i}.txt",content="ñ"*262144) for i in (0,1)]
            team_project.validate_attachments(docs)
            docs[0]["content"]+="a"
            with self.assertRaises(ValueError):
                team_project.validate_attachments(docs)
            payload=json.dumps({"attachments":[{}]*3}).encode()
            with self.assertRaises(ValueError):
                app.read_run(io.BytesIO(payload),len(payload))

    def test_model_and_history(self):
        os.environ["ECONEXO2_MODEL_LIMITS"]='{"codex:small":{"context":8192,"output":1024},"codex:big":{"context":262144}}'
        small=limits.history_bytes("codex","small","á"*1000)
        big=limits.history_bytes("codex","big","á"*1000)
        self.assertEqual(small,8192-1024-2000-256)
        self.assertGreater(big,115000)
        trail=[{"text":"ñ"*3000},{"text":"último"}]
        result=team_flow.recent_context(trail,{"job":8000},small)
        self.assertLessEqual(len(result.encode()),small)
        self.assertEqual(json.loads(result)[0]["delivery_offsets"],{"job":8000})
        self.assertEqual(json.loads(result)[1],trail[-1])
        self.assertEqual(json.loads(team_flow.recent_context(trail,{},big)),trail)
        self.assertEqual(len(trail),2)

    def test_model_catalogue_and_child(self):
        limits.remember("foo/bar",{"context_length":30000,"top_provider":{"max_completion_tokens":12000}})
        env=limits.provider_env("openrouter","foo/bar")
        with patch.dict(limits._catalogue,{},clear=True),patch.dict(os.environ,env):
            self.assertEqual(limits.output_tokens("openrouter","foo/bar","x",4096),12000)
            self.assertEqual(limits.output_tokens("openrouter","foo/bar","x"*29000,4096),744)
            with self.assertRaises(ValueError):
                limits.output_tokens("openrouter","foo/bar","x"*30000,4096)

    def test_payload_and_timeouts(self):
        os.environ.update(DEEPSEEK_API_KEY="fixture",ECONEXO2_TURN_SECONDS="360",
                          ECONEXO2_API_SECONDS="300",ECONEXO2_MODEL_LIMITS='{"deepseek:custom":{"output":9000}}')
        for model,expected in [("custom",9000),("other",4096),("",8192)]:
            opener=MagicMock()
            opener.open.return_value.__enter__.return_value=io.BytesIO(b'{"choices":[{"message":{"content":"OK"}}]}')
            with patch.object(provider_api,"build_opener",return_value=opener):
                provider_api.complete("deepseek",model,"test")
            self.assertEqual(json.loads(opener.open.call_args.args[0].data)["max_tokens"],expected)
            self.assertEqual(opener.open.call_args.kwargs["timeout"],300)
        os.environ["ECONEXO2_TURN_SECONDS"]="60"
        self.assertEqual(limits.api_timeout(),60)

    def test_invalid_configuration(self):
        with patch.dict(os.environ,ECONEXO2_ATTACHMENTS="-1"), self.assertRaises(ValueError):
            limits.inputs()
        with patch.dict(os.environ,ECONEXO2_MODEL_LIMITS='{"deepseek":{"output":false}}'), self.assertRaises(ValueError):
            limits.profile("deepseek","")


    def test_omitted_delivery_still_requires_review(self):
        seen={"first":None,"second":None}
        trail=[{"delivery":"first","text":"x"*1500},{"delivery":"second","text":"ok"}]
        displayed=json.loads(team_flow.recent_context(trail,seen,1024,initial=True))
        self.assertEqual(displayed[0]["delivery_offsets"],{"first":0,"second":None})
        self.assertEqual(seen["first"],0)
        self.assertEqual(displayed[1],trail[-1])
        with self.assertRaises(ValueError):
            team_flow.recent_context([{"observation":"x"*1500}],{},1024)
