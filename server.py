# -*- coding: utf-8 -*-
"""
Railway / 公网部署入口 —— 把 VN 剧本工作室（nv vn serve）跑成可公开访问的 Web 服务。

要点：
  · NV_PROJECT 指向打包进来的 书/ 目录（覆盖 nvlib 的项目解析）。
  · VN_HOST=0.0.0.0、端口取平台注入的 $PORT（Railway 会给）。
  · 启动前从环境变量物化 工具/.keys.env：仓库里不含真实密钥；
    若在 Railway 面板设了 DEEPSEEK_API_KEY / OPENAI_API_KEY，LLM 重写功能即可用，
    没设也不会崩（load_keys 只要文件存在就不退出）。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "工具")
BOOK = os.path.join(HERE, "书")

sys.path.insert(0, TOOL)
os.environ.setdefault("NV_PROJECT", BOOK)
os.environ.setdefault("VN_HOST", "0.0.0.0")
os.environ.setdefault("PYTHONUTF8", "1")


def materialize_keys():
    """从环境变量生成 工具/.keys.env。即使全空也写一个占位文件，
    保证 nvlib.load_keys() 不会因找不到文件而 sys.exit。"""
    path = os.path.join(TOOL, ".keys.env")
    pairs = [
        ("DEEPSEEK_API_KEY", os.environ.get("DEEPSEEK_API_KEY", "")),
        ("DEEPSEEK_BASE_URL", os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")),
        ("DEEPSEEK_MODEL", os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")),
        ("OPENAI_API_KEY", os.environ.get("OPENAI_API_KEY", "")),
        ("OPENAI_BASE_URL", os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")),
        ("OPENAI_MODEL", os.environ.get("OPENAI_MODEL", "gpt-4o")),
    ]
    lines = ["# 运行时由 server.py 从环境变量生成；仓库内不含真实密钥。\n"]
    lines += [f"{k}={v}\n" for k, v in pairs]
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines)


class _Args:
    """cmd_serve 需要的最小参数：port 与 writer。"""
    port = int(os.environ.get("PORT") or 8771)
    writer = None


if __name__ == "__main__":
    materialize_keys()
    import vn  # noqa: E402  延迟到 sys.path/env 就绪后再导入
    vn.cmd_serve(_Args())
