# -*- coding: utf-8 -*-
"""
nvlib —— 工具链共享库
=====================
统一收口：密钥加载、配置读取、Prompt 注册表、OpenAI 客户端构造。
让各脚本不再各自抄一份 load_keys()，也不再把 system prompt 写死在代码里。

- load_keys()        读 工具/.keys.env
- load_config()      读 工具/config.toml（极简解析，无第三方依赖）
- load_prompt(name)  读 工具/prompts/<name>.md（Prompt 注册表）
- client_for(prov)   按 provider 名（deepseek/openai）造 OpenAI 客户端 + 模型名
- root()/path()      工程根目录与相对路径解析
"""
import os, sys

try:
    sys.stdout.reconfigure(encoding="utf-8"); sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL_HOME = HERE                       # 工具家目录（所有书共用：脚本/预设/prompts）
PROJECT_ROOT = os.path.dirname(HERE)   # 默认项目根（向后兼容：工具父目录=当前书）


# ---------- 密钥 ----------
def load_keys():
    cfg, p = {}, os.path.join(HERE, ".keys.env")
    if not os.path.exists(p):
        sys.exit(f"找不到 {p}")
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1); cfg[k.strip()] = v.strip()
    return cfg


# ---------- 配置（极简 TOML 子集解析：key="v" / key=数字 / [节]） ----------
_CONFIG = None


def load_config():
    global _CONFIG
    if _CONFIG is not None:
        return _CONFIG
    cfg, section = {}, None
    p = os.path.join(HERE, "config.toml")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip(); cfg[section] = {}
            elif "=" in line and section is not None:
                k, v = line.split("=", 1)
                v = v.strip().strip('"').strip("'")
                cfg[section][k.strip()] = v
    _CONFIG = cfg
    return cfg


def conf(section, key, default=None):
    return load_config().get(section, {}).get(key, default)


# 项目级配置覆盖：<project>/.nv/config.toml（同极简解析）。让每本书可自定节拍/导出等，
# 不污染全局 工具/config.toml。解析序：项目级 > 全局 > default。
_PCONFIG = {}


def load_project_config():
    proj = project()
    if proj in _PCONFIG:
        return _PCONFIG[proj]
    cfg, section = {}, None
    p = os.path.join(proj, ".nv", "config.toml")
    if os.path.exists(p):
        for line in open(p, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("[") and line.endswith("]"):
                section = line[1:-1].strip(); cfg[section] = {}
            elif "=" in line and section is not None:
                k, v = line.split("=", 1)
                cfg[section][k.strip()] = v.strip().strip('"').strip("'")
    _PCONFIG[proj] = cfg
    return cfg


def pconf(section, key, default=None):
    """项目级优先的配置读取：<project>/.nv/config.toml 覆盖全局 config.toml。"""
    pv = load_project_config().get(section, {}).get(key)
    if pv is not None:
        return pv
    return conf(section, key, default)


def project():
    """当前【项目数据根】（每本书一个目录）。解析序：NV_PROJECT 环境变量 >
    config[workspace]project > config[workspace]root > 默认(工具父目录=当前书)。
    一对话一本书：开会话时 export NV_PROJECT 或 nv use <书目录> 即切书。"""
    p = (os.environ.get("NV_PROJECT") or conf("workspace", "project", "")
         or conf("workspace", "root", "") or PROJECT_ROOT)
    return os.path.abspath(p)


def root():
    return project()


def path(rel):
    """相对【项目数据根】解析为绝对路径；已是绝对路径则原样返回。"""
    return ppath(rel)


def ppath(rel):
    """项目数据根下的路径（书内容：章节/追踪/设定/大纲/章节工作区/进度.md…）。"""
    if os.path.isabs(rel):
        return rel
    return os.path.join(project(), rel)


def tpath(rel):
    """工具家目录下的路径（共用资源：prompts/genres/tropes/structures/scenarios）。"""
    if os.path.isabs(rel):
        return rel
    return os.path.join(TOOL_HOME, rel)


def state_dir():
    """本书专属状态目录 <project>/.nv/（kg.db/novel_index.db/居民档案.json/genre.txt）。"""
    d = os.path.join(project(), ".nv")
    os.makedirs(d, exist_ok=True)
    return d


def state(name):
    return os.path.join(state_dir(), name)


# ---------- Prompt 注册表 ----------
def load_prompt(name):
    """读 工具/prompts/<name>.md。找不到则返回空串（调用方应自带兜底）。"""
    p = os.path.join(HERE, "prompts", f"{name}.md")
    if os.path.exists(p):
        return open(p, encoding="utf-8").read().strip()
    return ""


# ---------- LLM 客户端 ----------
def client_for(cfg, provider):
    from openai import OpenAI
    if provider == "openai":
        return (OpenAI(api_key=cfg["OPENAI_API_KEY"],
                       base_url=cfg.get("OPENAI_BASE_URL", "https://api.openai.com/v1"), timeout=180),
                cfg.get("OPENAI_MODEL", "gpt-4o"))
    return (OpenAI(api_key=cfg["DEEPSEEK_API_KEY"],
                   base_url=cfg.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"), timeout=180),
            cfg.get("DEEPSEEK_MODEL", "deepseek-chat"))


def chat(client, model, system, user, temperature=0.4, retries=2):
    import time
    last = ""
    for _ in range(retries + 1):
        try:
            r = client.chat.completions.create(
                model=model, temperature=temperature,
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user}])
            return r.choices[0].message.content
        except Exception as e:
            last = str(e); time.sleep(1.5)
    return f"__ERROR__ {last}"


def extract_json(text, kind="object"):
    import json, re
    if not text or text.startswith("__ERROR__"):
        return None
    text = re.sub(r"```(json)?", "", text)
    m = re.search(r"\{.*\}" if kind == "object" else r"\[.*\]", text, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None
