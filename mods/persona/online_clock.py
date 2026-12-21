# -*- coding: utf-8 -*-
r"""模型累计在线时钟 —— "满 N 小时"一律指模型在线时长，不是现实时间。

通用化自 G 盘 nana_online_clock.py。人格底色整理按"模型在线满 6 小时"判断间隔，
不能用现实时间（机器睡眠/关机会误算）。由看门狗每 tick 调 tick(model_on)：
  - model_on=True：把距上次 tick 的现实时长累加进 total_sec；
  - model_on=False：不累加，只更新 last_tick。
防跳变：单次 dt > MAX_DT（默认 300s）视为异常（睡眠/时钟调整），保守不计。
持久化 JSON；纯 stdlib、零 token。NANA_ONLINE_CLOCK_FILE 可覆盖状态路径。
"""
import os
import json
import time


class OnlineClock:
    def __init__(self, path=None, max_dt=300, log=None):
        self.path = path or os.environ.get("NANA_ONLINE_CLOCK_FILE")
        self.max_dt = max_dt
        self.log = log or (lambda m: None)

    def _load(self):
        try:
            if self.path and os.path.exists(self.path):
                with open(self.path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception:
            pass
        return {"total_sec": 0.0, "last_tick": 0.0, "last_on": False, "updated_at": ""}

    def _save(self, d):
        if not self.path:
            return
        try:
            parent = os.path.dirname(self.path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except Exception as ex:
            self.log("[在线时钟] 保存失败: %s" % ex)

    def tick(self, model_on):
        d = self._load()
        now = time.time()
        last = float(d.get("last_tick", 0) or 0)
        if model_on and last > 0:
            dt = now - last
            if 0 <= dt <= self.max_dt:
                d["total_sec"] = float(d.get("total_sec", 0) or 0) + dt
            else:
                self.log("[在线时钟] 异常 dt=%.0fs，保守不计" % dt)
        d["last_tick"] = now
        d["last_on"] = bool(model_on)
        d["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self._save(d)
        return d["total_sec"]

    def online_sec(self):
        return float(self._load().get("total_sec", 0) or 0)

    def online_hours(self):
        return self.online_sec() / 3600.0

    def set_for_test(self, hours):
        d = self._load()
        d["total_sec"] = float(hours) * 3600.0
        self._save(d)

    def status(self):
        d = self._load()
        return {"online_hours": round(float(d.get("total_sec", 0) or 0) / 3600.0, 2),
                "last_on": d.get("last_on"), "updated_at": d.get("updated_at", "")}


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        clk = OnlineClock(path=os.path.join(td, "clock.json"))
        clk.tick(True)
        clk.set_for_test(12.5)
        assert abs(clk.online_hours() - 12.5) < 0.01
        clk.tick(False)  # 离线不累加
        assert abs(clk.online_hours() - 12.5) < 0.01
        print("ONLINE-CLOCK SELF-CHECK OK |", clk.status())
