"""Hardware detection and recommended Ollama model tier profiles."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass


@dataclass(slots=True)
class HardwareProfile:
    os_name: str
    arch: str
    cpu_cores: int
    ram_gb: float
    free_disk_gb: float
    accelerator: str
    tier: str  # A | B | C
    recommended_chat_model: str
    recommended_verifier_model: str
    recommended_embedding_model: str
    recommended_reranker_model: str
    recommended_ocr_model: str


def detect_hardware() -> HardwareProfile:
    os_name = platform.system()
    arch = platform.machine()
    cpu_cores = os.cpu_count() or 4

    ram_bytes = 0
    if os_name == "Darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2).strip()
            ram_bytes = int(out)
        except Exception:
            ram_bytes = 16 * (1024**3)
    elif os.path.exists("/proc/meminfo"):
        try:
            with open("/proc/meminfo", encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("MemTotal:"):
                        ram_bytes = int(line.split()[1]) * 1024
                        break
        except Exception:
            ram_bytes = 16 * (1024**3)
    ram_gb = round(ram_bytes / (1024**3), 1)

    usage = shutil.disk_usage("/")
    free_disk_gb = round(usage.free / (1024**3), 1)

    accelerator = "cpu"
    if os_name == "Darwin" and arch == "arm64":
        accelerator = "apple_metal_unified"
    elif shutil.which("nvidia-smi"):
        accelerator = "nvidia_cuda"

    if (accelerator == "apple_metal_unified" and ram_gb >= 48) or (accelerator == "nvidia_cuda" and ram_gb >= 64):
        tier = "C"
        chat, verifier, embed, rerank, ocr = (
            "qwen3.5:27b",
            "gemma4:12b",
            "qwen3-embedding:4b",
            "dengcao/Qwen3-Reranker-4B:Q8_0",
            "gemma4:12b",
        )
    elif (accelerator in {"apple_metal_unified", "nvidia_cuda"} and ram_gb >= 15) or ram_gb >= 32:
        tier = "B"
        chat, verifier, embed, rerank, ocr = (
            "qwen3.5:4b",
            "gemma4:e2b",
            "qwen3-embedding:0.6b",
            "hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0",
            "gemma4:e2b",
        )
    else:
        tier = "A"
        chat, verifier, embed, rerank, ocr = (
            "qwen3.5:2b",
            "gemma4:e2b",
            "qwen3-embedding:0.6b",
            "hf.co/Mungert/Qwen3-Reranker-0.6B-GGUF:Q8_0",
            "gemma4:e2b",
        )

    return HardwareProfile(
        os_name=os_name,
        arch=arch,
        cpu_cores=cpu_cores,
        ram_gb=ram_gb,
        free_disk_gb=free_disk_gb,
        accelerator=accelerator,
        tier=tier,
        recommended_chat_model=chat,
        recommended_verifier_model=verifier,
        recommended_embedding_model=embed,
        recommended_reranker_model=rerank,
        recommended_ocr_model=ocr,
    )
