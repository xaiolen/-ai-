# -*- coding: utf-8 -*-
"""便携 Ollama 运行时管理。

目标：安装包把 Ollama 放在安装目录 runtime/ollama，不写系统 PATH、不写 D 盘。
应用启动时自动拉起 ollama serve，并把 models/minimind-cua.gguf 注册成 minimind-cua。
7B/3B 主模型不硬塞安装包，按需下载。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from .config import ROOT
from . import endpoints

RUNTIME = ROOT / "runtime"
OLLAMA_DIR = RUNTIME / "ollama"
OLLAMA_EXE = OLLAMA_DIR / "ollama.exe"
MODELS_DIR = RUNTIME / "ollama_models"
LOG_DIR = RUNTIME / "logs"
# 端口不写死：跟随 config.endpoints（换端口只需改配置）。
def HOST() -> str:  # noqa: N802 - 兼容旧调用点
    return endpoints.ollama_netloc()


class OllamaManager:
    _lock = threading.Lock()

    def __init__(self, cfg: Dict[str, Any], log=None):
        self.cfg = cfg or {}
        self.log = log or (lambda *a, **k: None)
        self.proc: Optional[subprocess.Popen] = None

    def exe(self) -> Optional[Path]:
        for p in (OLLAMA_EXE, OLLAMA_DIR / "bin" / "ollama.exe"):
            if p.exists():
                return p
        return None

    def _env(self) -> Dict[str, str]:
        env = dict(os.environ)
        env["OLLAMA_HOST"] = HOST()
        env["OLLAMA_MODELS"] = str(MODELS_DIR)
        env["OLLAMA_KEEP_ALIVE"] = "30m"
        env.setdefault("OLLAMA_ORIGINS", "http://127.0.0.1,http://localhost")
        return env

    def _tags(self, timeout: float = 2.0) -> Dict[str, Any]:
        try:
            with urllib.request.urlopen(f"{endpoints.ollama_base()}/api/tags", timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
                return data if isinstance(data, dict) else {}
        except Exception as e:
            return {"_error": str(e)}

    def wait(self, seconds: float = 45.0) -> bool:
        end = time.time() + max(1.0, seconds)
        while time.time() < end:
            tags = self._tags(1.5)
            if tags.get("models") is not None:
                return True
            time.sleep(0.5)
        return False

    def ensure(self) -> Dict[str, Any]:
        with self._lock:
            if self.wait(1.5):
                return {"ok": True, "already": True, "models": self._model_names()}
            exe = self.exe()
            if not exe:
                return {"ok": False, "error": "安装目录缺少 runtime/ollama/ollama.exe；"
                                               "请重新安装内置 Ollama 的安装包"}
            MODELS_DIR.mkdir(parents=True, exist_ok=True)
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            out = LOG_DIR / "ollama.log"
            err = LOG_DIR / "ollama.err.log"
            try:
                self.proc = subprocess.Popen(
                    [str(exe), "serve"], cwd=str(OLLAMA_DIR), env=self._env(),
                    stdout=open(out, "a", encoding="utf-8", errors="ignore"),
                    stderr=open(err, "a", encoding="utf-8", errors="ignore"),
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception as e:
                return {"ok": False, "error": f"Ollama 启动失败：{e}"}
            if not self.wait(45.0):
                return {"ok": False, "error": f"Ollama 启动超时，查看 {out}"}
            reg = self.register_minimind()
            return {"ok": True, "already": False, "models": self._model_names(), "minimind": reg}

    def _model_names(self) -> list[str]:
        tags = self._tags(2.0)
        return [str(m.get("name") or "") for m in (tags.get("models") or []) if isinstance(m, dict)]

    def register_minimind(self) -> Dict[str, Any]:
        exe = self.exe()
        mm = ROOT / "models" / "minimind-cua.gguf"
        if not exe or not mm.exists():
            return {"ok": False, "error": "缺少 ollama.exe 或 minimind-cua.gguf"}
        if "minimind-cua" in self._model_names():
            return {"ok": True, "already": True}
        mf = ROOT / "models" / "Modelfile.minimind"
        tpl = '''FROM __MM__
TEMPLATE """<|im_start|>system
{{ .System }}<|im_end|>
<|im_start|>user
{{ .Prompt }}<|im_end|>
<|im_start|>assistant
<think>

</think>

"""
PARAMETER stop "<|im_end|>"
PARAMETER temperature 0
PARAMETER top_p 0.9
PARAMETER num_ctx 512
'''
        try:
            mf.write_text(tpl.replace("__MM__", str(mm).replace("\\", "/")), encoding="utf-8")
            r = subprocess.run([str(exe), "create", "minimind-cua", "-f", str(mf)],
                               cwd=str(ROOT / "models"), env=self._env(),
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=180,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                return {"ok": True, "created": True}
            return {"ok": False, "error": (r.stderr or r.stdout or "")[-500:]}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def stop(self) -> None:
        """停本进程拉起的 Ollama，并兜底清理其派生的 llama-server 子进程。"""
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        # ollama serve 派生的 llama-server 不会随父进程一起退出，需按安装目录兜底清理
        try:
            from . import proc_util
            proc_util.kill_root_tree(str(ROOT), ["llama-server.exe", "llama-server"],
                                     self_pid=__import__("os").getpid())
        except Exception:
            pass

    def optional_pull(self, model: str) -> Dict[str, Any]:
        """高配客户按需下载 7B/3B；不在安装包里内置大模型。"""
        exe = self.exe()
        if not exe:
            return {"ok": False, "error": "缺少 ollama.exe"}
        if model in self._model_names():
            return {"ok": True, "already": True}
        try:
            r = subprocess.run([str(exe), "pull", model], cwd=str(OLLAMA_DIR),
                               env=self._env(), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=3600,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return {"ok": r.returncode == 0, "stdout": (r.stdout or "")[-800:],
                    "stderr": (r.stderr or "")[-800:]}
        except Exception as e:
            return {"ok": False, "error": str(e)}
