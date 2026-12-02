"""Fetch and cache public records through a bounded worker process."""

import json
import subprocess
import sys
from datetime import datetime

from .config import ROOT, TZ


class Collector:
    def __init__(self, directory, config=None, refresh=False):
        self.directory = directory
        self.timeout = 30 if config is None else config["timeout"]
        self.refresh = refresh
        self.errors, self.sources = {}, {}
        directory.mkdir(parents=True, exist_ok=True)

    def get(self, key, function, *, refresh_cache=False, **kwargs):
        path = self.directory / f"{key}.json"
        meta = path.with_suffix(".meta.json")
        if path.exists() and meta.exists() and not (self.refresh or refresh_cache):
            self.sources[key] = json.loads(meta.read_text())
            return json.loads(path.read_text())
        tmp = path.with_suffix(".tmp")
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "stock_review.market.worker",
                    function,
                    json.dumps(kwargs),
                    str(tmp.resolve()),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
            if result.returncode:
                raise RuntimeError(
                    result.stderr.strip().splitlines()[-1]
                    if result.stderr
                    else "接口进程失败"
                )
            data = json.loads(tmp.read_text())
            if not data:
                raise ValueError("接口返回空数据")
            tmp.replace(path)
            info = {
                "interface": function,
                "parameters": kwargs,
                "captured_at": datetime.now(TZ).isoformat(),
            }
            meta.write_text(json.dumps(info, ensure_ascii=False, indent=2))
            self.sources[key] = info
            self.errors.pop(key, None)
            return data
        except Exception as exc:
            self.errors[key] = f"{type(exc).__name__}: {exc}"
            tmp.unlink(missing_ok=True)
            return None
