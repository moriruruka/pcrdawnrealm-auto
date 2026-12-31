"""离线更新、回退、版本一致性测试。只修改临时样本。"""
import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path[:0] = [str(SRC), str(SRC / "tools"), str(ROOT / "tools")]
import data_guard as guard
import sync_upstream as sync
from longniang_pcr.sim import install, snapshots
from longniang_pcr.sim import gamedata as G
from longniang_pcr.sim.gamedata import GameData
from longniang_pcr.sim.simulator import Simulator, _kill_leftover
from gui_sim import SimKeeper


class Folder(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)


class PublicData(Folder):
    def setUp(self):
        super().setUp()
        for rel in guard.FILES:
            dest = self.root / rel
            dest.parent.mkdir(exist_ok=True, parents=True)
            shutil.copy2(SRC / rel, dest)
        self.before = {r:(self.root / r).read_bytes() for r in guard.FILES}
        self.raw = {r:v + b"\n " for r,v in list(self.before.items())[:2]}
        self.rows = [dict(path=r, state="有更新", sha=sync.blob_sha(v), size=len(v),
                          local_sha=sync.local_sha(self.root / r)) for r,v in self.raw.items()]
        mapping = {sync.blob_sha(v):v for v in self.raw.values()}
        p = patch.object(sync, "_blob_text", side_effect=mapping.__getitem__)
        self.download = p.start()
        self.addCleanup(p.stop)

    def apply(self):
        return sync.apply(self.root, "v1.20", self.rows, True)

    def unchanged(self):
        self.assertEqual(self.before,{r:(self.root/r).read_bytes() for r in guard.FILES})
        self.assertFalse((self.root/"data/backup/pending.json").exists())

    def test_update_and_undo(self):
        self.assertEqual(self.apply(),0)
        rec = sync.backup_info(self.root)
        for rel, raw in self.raw.items():
            self.assertEqual((self.root/rel).read_bytes(),raw)
        self.assertEqual(sync.restore_last(self.root,rec["backup"]),2)
        self.unchanged()
        self.assertNotEqual(sync.backup_info(self.root)["backup"],rec["backup"])

    def test_rollback_refuses_edited_target(self):
        self.apply()
        rec = sync.backup_info(self.root)
        dest = self.root / guard.FILES[0]
        dest.write_bytes(b"local modification")
        with self.assertRaisesRegex(ValueError,"已再次修改"):
            sync.restore_last(self.root,rec["backup"])
        self.assertEqual(dest.read_bytes(), b"local modification")

    def test_rollback_refuses_tampered_copy(self):
        self.apply()
        rec = sync.backup_info(self.root)
        (self.root/"data/backup"/rec["backup"]/guard.FILES[0]).write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "备份校验失败"):
            sync.restore_last(self.root,rec["backup"])

    def test_reject_sha_before_write(self):
        self.download.side_effect = lambda sha: b"x" * self.rows[0]["size"]
        with self.assertRaisesRegex(ValueError,"清单不符"):
            self.apply()
        self.unchanged()

    def test_partial_write_recovers(self):
        original = sync._write
        second = guard.FILES[1]
        def fail(path, data):
            if path == self.root / second and data == self.raw[second]:
                raise OSError("设备无空间")
            original(path,data)
        with patch.object(sync,"_write",side_effect=fail), self.assertRaises(OSError):
            self.apply()
        self.unchanged()

    def test_next_start_recovers_interruption(self):
        self.apply()
        r = sync.backup_info(self.root)
        (self.root/"data/backup/pending.json").write_text(json.dumps(r),"utf8")
        sync.recover(self.root)
        self.unchanged()
        sync.recover(self.root)
        self.unchanged()

    def test_concurrent_modification_detected(self):
        (self.root/guard.FILES[0]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"已变化"):
            self.apply()
        self.download.assert_not_called()

    def test_reject_unknown_targets_and_incomplete_release(self):
        with self.assertRaises(ValueError):
            sync._relative(self.root,"data/../config/settings.json")
        with self.assertRaises(ValueError):
            sync.apply(self.root,"v1.20",[dict(state="上游没有")],True)
        with self.assertRaises(ValueError):
            sync.apply(self.root,"../../other",self.rows,True)
        self.unchanged()

    def test_schema_guards(self):
        for k in guard.FILES:
            with self.subTest(k=k), self.assertRaises(ValueError):
                guard.validate(self.root,{k:b"{}"})
        k = guard.FILES[4]
        v = json.loads(self.before[k])
        v["version"]["request"] += 1
        with self.assertRaisesRegex(ValueError,"请求格式不同"):
            guard.validate(self.root,{k:json.dumps(v).encode()})
        v["version"]["request"] -= 1
        next(iter(v["targets"].values()))["z"]["123456"] = float("nan")
        with self.assertRaisesRegex(ValueError,"单人评分表损坏"):
            guard.validate(self.root,{k:json.dumps(v).encode()})

    def test_lock_exclusivity(self):
        with sync.transaction(self.root):
            with self.assertRaises(OSError):
                sync.recover(self.root)

    def test_transient_error_retried(self):
        with patch.object(sync.urllib.request,"urlopen", side_effect=[TimeoutError(), io.BytesIO(b"ok")]), \
             patch.object(sync.time,"sleep"):
            self.assertEqual(sync._get(sync.API), b"ok")


class GameDataChecks(Folder):
    def setUp(self):
        super().setUp()
        # 在临时目录构造满足完整性校验的快照。既不依赖已安装数据库，也不跳过校验。
        gd = GameData("202601010000", ex_format=G.EX_FORMAT, fes=(1,),
                      ex_items={1: G.ExItem(1, "样例", 5, 1)})
        for i in range(1, 281):
            area = (3, 5)[i % 2]
            kind = ("normal", "extreme", "boss")[i % 3]
            gd.quests[i] = G.Quest(i, kind, area, i, (G.Enemy(i, "敌人", 1, 20),), 500 + 10 * area)
            gd.units[i] = G.Unit(i, str(i), 1, 100, (), "")
            gd.npc[i] = G.NpcBuild(1, 1, 1, (0,) * 6, 0, -1)
        gd.relics = {i: G.Relic(i, str(i), 1, 1, 1, 100, "") for i in range(90)}
        gd.guilds = {str(i): G.Guild(i, str(i), 1, 1, 1) for i in range(8)}
        gd.marks = {i: str(i) for i in range(4)}
        self.src = self.root / "fixture" / f"cn_{gd.version}.json"
        gd.save(self.src)
        self.dest = self.root/self.src.name
        shutil.copy2(self.src,self.dest)
        self.v = self.src.stem[3:]

    def test_wrong_version_is_not_substituted(self):
        self.assertEqual(snapshots.load(self.root,self.root,self.v).version,self.v)
        with self.assertRaises(FileNotFoundError):
            snapshots.load(self.root,self.root,"209901010000")
        with self.assertRaises(ValueError):
            snapshots.load(self.root,self.root,"")
        self.assertEqual(self.dest.read_bytes(),self.src.read_bytes())

    def test_corrupt_database_preserves_snapshot(self):
        import sqlite3
        (self.root/f"prod{self.v}.db").write_bytes(b"not a database"*60)
        with self.assertRaises((sqlite3.DatabaseError,ValueError)):
            snapshots.load(self.root,self.root,self.v,force=True)
        self.assertEqual(self.dest.read_bytes(),self.src.read_bytes())

    def test_corrupt_or_wrong_snapshot_rejected(self):
        gd=GameData.load(self.src)
        with self.assertRaises(ValueError):
            snapshots.verify(gd,"209901010000")
        gd.quests.clear()
        with self.assertRaisesRegex(ValueError,"关卡"):
            snapshots.verify(gd,self.v)

    def test_order_independent_cache(self):
        sim = Simulator.__new__(Simulator)
        sim.status = Mock(data_versions=["10067700","10067000",self.v])
        key=sim.data_key()
        sim.status.data_versions.reverse()
        self.assertEqual(key,sim.data_key())


class CalculatorInstall(Folder):
    def setUp(self):
        super().setUp()
        p=patch.object(install.paths,"runtime_dir",return_value=self.root)
        p.start()
        self.addCleanup(p.stop)
        self.rel=install.Release("v2.11.1","win-x64.zip",install.SOURCE_URL+"/releases/download/v2.11.1/win-x64.zip",6,
                                 digest="sha256:"+hashlib.sha256(b"sample").hexdigest())

    def test_local_zip_uses_cached_release_metadata(self):
        path=self.root/"PCRCalculator-2.11.1-win-x64.zip"
        path.write_bytes(b"sample")
        local=install.Local(path,"zip",self.rel)
        self.assertFalse(install.verify_local_zip(local))
        with patch.object(install,"check_memo",return_value={"release":vars(self.rel)}):
            self.assertTrue(install.verify_local_zip(local))
            path.write_bytes(b"SAMPLE")
            with self.assertRaisesRegex(ValueError,"SHA-256"):
                install.verify_local_zip(local)
            path.write_bytes(b"short")
            with self.assertRaisesRegex(ValueError,"大小"):
                install.verify_local_zip(local)

    def test_digest(self):
        def response(raw):
            x=io.BytesIO(raw)
            x.headers={"Content-Length":len(raw)}
            return x
        with patch.object(install.urllib.request,"urlopen",side_effect=[response(b"sample"),response(b"SAMPLE")]):
            dest=install.download(self.rel)
            with self.assertRaisesRegex(OSError,"SHA-256"):
                install.download(self.rel)
            self.assertEqual(dest.read_bytes(),b"sample")
        self.rel.digest=""
        with self.assertRaisesRegex(ValueError,"SHA-256"):
            install.download(self.rel)

    def test_interrupted_download_cleans_partial(self):
        for stop in (False,True):
            response=io.BytesIO(b"oversized")
            response.headers={}
            with patch.object(install.urllib.request,"urlopen",return_value=response):
                with self.assertRaises(OSError):
                    install.download(self.rel,stop=lambda:stop)
            self.assertFalse(list((self.root/"tmp").glob("*.part")))

    def test_same_version_installed_separately(self):
        z=self.root/"sdk.zip"
        with zipfile.ZipFile(z,"w") as f:
            f.writestr("2.11.1/server/PCRCalculatorServer.exe",b"fixture")
        first=install.extract_server(z,self.rel)
        install.set_current(self.rel.tag,first)
        old=install.current()
        self.assertEqual(Path(old["server_dir"]),first)
        self.assertFalse(Path(install._read(install.home()/"current.json")["server_dir"]).is_absolute())
        again=install.extract_server(z,self.rel)
        self.assertNotEqual(first,again)
        self.assertEqual((first/"PCRCalculatorServer.exe").read_bytes(),b"fixture")
        self.assertEqual(old,install.current())
        self.assertTrue((again.parent/".pending").exists())
        install._write(install.home()/"health.json",dict(results={self.rel.tag:[[1]]}))
        self.assertEqual(Path(install.recover({})["server_dir"]),first)

    def test_invalid_paths(self):
        z=self.root/"sdk.zip"
        with zipfile.ZipFile(z,"w") as f:
            f.writestr("v/server/../surprise",b"fixture")
        with self.assertRaises(ValueError):
            install.extract_server(z,self.rel)
        self.rel.tag = "v../other"
        with self.assertRaises(ValueError):
            install.extract_server(z,self.rel)

    def test_state_rejects_malformed_port_and_inconsistent_versions(self):
        from longniang_pcr.sim.simulator import READY
        class Probe(Simulator):
            state_file = self.root/"sim.json"
        sim=Probe.__new__(Probe)
        state=dict(state=READY,pid=37,port=18731,owner_pid=42,data_versions=["202612111840"],cn_version="202612111840")
        sim.state_file.write_text(json.dumps(state))
        self.assertEqual(sim._read_state(),state)
        for k,v in [("pid",-1),("port",80000),("owner_pid","bad"),("cn_version","202611302102"),("data_versions",{})]:
            sim.state_file.write_text(json.dumps({**state,k:v}))
            self.assertIsNone(sim._read_state())

    def test_attach_requires_server_identity(self):
        from longniang_pcr.sim.simulator import _same_server
        exe = self.root/"PCRCalculatorServer.exe"
        p = Mock()
        p.exe.return_value=str(exe)
        p.cmdline.return_value=[str(exe),"--server","--port","18731","--host","127.0.0.1"]
        self.assertTrue(_same_server(p,exe,18731))
        self.assertFalse(_same_server(p,exe,18732))
        self.assertFalse(_same_server(p,self.root/"other.exe",18731))
        p.cmdline.return_value[-1]="0.0.0.0"
        self.assertFalse(_same_server(p,exe,18731))

    def test_unrelated_process_is_never_terminated(self):
        f=self.root/"sim_server.json"
        f.write_text('{"pid": 42, "port": 18731}',"utf8")
        fake=Mock()
        fake.exe.return_value=str(self.root/"other.exe")
        with patch("longniang_pcr.sim.simulator._pid_alive",return_value=True),patch("psutil.Process",return_value=fake):
            self.assertFalse(_kill_leftover(f,self.root/"PCRCalculatorServer.exe"))
        fake.terminate.assert_not_called()

    def test_busy_or_closing_keeper_rejects_update(self):
        keeper=SimKeeper(SRC)
        keeper.job="warm"
        self.assertFalse(keeper.install_latest()[0])
        self.assertFalse(keeper.restart()[0])
        keeper.job=""
        keeper.stop()
        self.assertFalse(keeper.install_latest()[0])
        self.assertFalse(keeper.restart()[0])


if __name__ == "__main__":
    unittest.main()
