"""R3 双塔推断适配。仅用于产生候选，不直接给出可执行队伍。"""
import collections
import hashlib
import itertools
import json
import math
import sys
import time

import numpy as np
import onnxruntime as ort

MODEL = "r3_v3_a128_b128_dist4_s45"


class Towers:
    def __init__(self, nn, provider="CPUExecutionProvider"):
        sys.path.insert(0, str(nn / "src"))
        from labyrinth_nn.catalog.schema import FeatureCatalog
        from labyrinth_nn.data.dataset import build_vocab_maps
        base = nn / "models" / MODEL
        self.manifest = json.loads((base / "manifest.json").read_text("utf-8"))
        sums = {line.split()[1]: line.split()[0] for line in (base/"SHA256SUMS.txt").read_text("utf-8").splitlines() if line.strip()}
        for f in ("tower_a.onnx", "tower_b.onnx", "feature_pack.json", "golden_io.json", "manifest.json"):
            actual = hashlib.sha256((base / f).read_bytes()).hexdigest()
            if actual != sums[f]:
                raise ValueError("模型文件校验失败 " + f)
        self.c = FeatureCatalog.load(base / "feature_pack.json")
        self.maps = build_vocab_maps(self.c)
        opt = ort.SessionOptions()
        opt.log_severity_level = 3
        opt.intra_op_num_threads = opt.inter_op_num_threads = 1
        for key in ("intra", "inter"):
            opt.add_session_config_entry("session." + key + "_op.allow_spinning", "0")
        if provider == "DmlExecutionProvider":
            opt.enable_mem_pattern = False
            opt.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self.a, self.b = [ort.InferenceSession(str(base / (tower + ".onnx")), opt, providers=[provider])
                          for tower in ("tower_a", "tower_b")]
        if any(m.get_providers()[0] != provider for m in (self.a, self.b)):
            raise RuntimeError("未加载指定的执行后端")
        cases = json.loads((base / "golden_io.json").read_text("utf-8"))["cases"]
        err = 0
        for case in cases:
            for tower, model in (("tower_a", self.a), ("tower_b", self.b)):
                ref = case[tower]
                actual = self.infer(model, ref["inputs"])
                for k, v in ref["outputs"].items():
                    np.testing.assert_allclose(actual[k], v, atol=1e-4, rtol=1e-4)
                    err = max(err, float(np.max(np.abs(actual[k].astype(float) - v))))
        self.golden = dict(cases=len(cases), max_abs=err, db=self.c.db_version, provider=self.a.get_providers())

    @staticmethod
    def infer(model, inputs):
        dtypes = {"tensor(float)": np.float32, "tensor(int64)": np.int64, "tensor(bool)": np.bool_}
        args = {spec.name: np.asarray(inputs[spec.name], dtype=dtypes[spec.type]) for spec in model.get_inputs()}
        return dict(zip([o.name for o in model.get_outputs()], model.run(None, args)))

    def rank(self, sit, qid, rng):
        from labyrinth_nn.data.dataset import featurize_sample, team_features
        from labyrinth_nn.data.sample_schema import BattleSample
        c = self.c
        q = c.quests[qid]
        roster, relics = list(sit.roster), list(sit.relics)
        if not 5 <= len(roster) <= 64 or len(relics) > 32:
            raise ValueError("模型不支持当前名单或遗物数量")
        roles = collections.Counter(c.units[u].role_id for u in roster)
        talents = collections.Counter(c.units[u].talent_id for u in roster)
        sample = BattleSample("controlled", "eval", "sim", c.db_version, qid, q.canonical_wave_sig, q.bucket,
                              q.area, 5, 0, roster[:5], roster, len(roster), [roles[i] for i in range(1, 9)],
                              [talents[i] for i in range(1, 6)], relics, c.mark_stacks_for_relics(relics), sit.coins)
        f = featurize_sample(c, sample, **self.maps)
        pos = {u: n for n, u in enumerate(f["roster_raw_ids"]) if u}
        ctx = self.infer(self.a, {k: [v] for k, v in f.items()})
        ordered = sorted(roster, key=lambda uid: -ctx["unit_affinity"][0, pos[uid]])
        teams = dict.fromkeys([tuple(sorted(ordered[:5]))])
        if math.comb(len(roster), 5) <= 1024:
            teams = dict.fromkeys(itertools.combinations(roster, 5))
        while len(roster) >= 13 and len(teams) < 512:
            pool = ordered if len(teams) >= 256 else ordered[:max(14, len(roster)//2)]
            teams[tuple(sorted(rng.sample(pool, 5)))] = 1
        teams = list(teams)
        features = [team_features(c, t, relics, min(1, sit.coins/10000), min(1, len(roster)/25)) for t in teams]
        b = {k: [x[k] for x in features] for k in ("team_slot_mask", "team_pos_matrix", "team_synergy")}
        b["team_roster_pos"] = [[pos[u] for u in x["team_unit_ids_sorted"]] for x in features]
        for k in ("roster_ctx", "context_summary", "env_tokens", "env_mask"):
            b[k] = np.repeat(ctx[k], len(teams), axis=0)
        t0 = time.perf_counter()
        pred = self.infer(self.b, b)
        ms = 1000 * (time.perf_counter() - t0)
        cal = self.manifest["tower_b"]["bucket_calibration"]
        params = cal["buckets"].get(q.bucket, cal["global"])
        p = pred["outcome_probs"].astype(float)[:, 0].clip(1e-10, 1-1e-10)
        win = 1/(1+np.exp(-(np.log(p/(1-p))/params["temperature"] + params["bias"])))
        metric = win*(1 + 0.45*pred["win_rem_time"].ravel()) + (1-win)*0.6*pred["damage_mean"].ravel()
        return [teams[i] for i in np.argsort(-metric)], ms
