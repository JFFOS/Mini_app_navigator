"""Discover local projects and the Python env each one uses.

Feeds the "project terminals" picker: open a Terminal window (and optionally
Claude Code) in a project folder with that project's conda env activated —
without starting PyCharm.

PyCharm is never launched. Its settings files are only *read*, because they
already record which interpreter each project uses:

  * <project>/.idea/misc.xml        project-jdk-name="Lucky_Vicky (2)"
  * <config>/options/jdk.table.xml  that name -> .../envs/Lucky_Vicky/bin/python
  * <config>/options/recentProjects.xml  which projects exist, and how recently
                                         each was used (for sort order)

When a project has no recorded interpreter, a conda env with the project's own
folder name is used if there is one. Everything here is best-effort: a missing
or unreadable file just means less is detected, never an error.
"""

import glob
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Dict, List, Optional

HOME = os.path.expanduser("~")
PROJECTS_DIR = os.path.join(HOME, "PycharmProjects")
JETBRAINS_DIR = os.path.join(HOME, "Library", "Application Support", "JetBrains")
# Usual conda install locations, searched for an env named after a project.
CONDA_BASES = [os.path.join(HOME, d) for d in
               ("anaconda3", "miniconda3", "miniforge3", "mambaforge")] + \
              ["/opt/anaconda3", "/opt/miniconda3", "/opt/homebrew/anaconda3"]

# Where conda records every env it has created, wherever it lives.
CONDA_ENVS_FILE = os.path.join(HOME, ".conda", "environments.txt")

# The bundled helper that opens and tracks the Terminal window.
TERMINAL_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "project_terminal.command")
MODE_SHELL = "shell"
MODE_CLAUDE = "claude"
MODE_LABELS = {MODE_SHELL: "Terminal", MODE_CLAUDE: "Claude"}


@dataclass
class Project:
    name: str
    path: str
    env: str = ""          # env prefix dir (e.g. ~/anaconda3/envs/Lucky), or ""
    last_used: int = 0     # ms timestamp from PyCharm, 0 when unknown

    def env_label(self) -> str:
        return env_label(self.env, self.path)


def env_label(env: str, project_dir: str = "") -> str:
    """Short display name for an env: conda name, or a venv's path."""
    if not env:
        return ""
    if os.path.isdir(os.path.join(env, "conda-meta")):
        # A conda base install has no "envs/<name>" parent.
        parent = os.path.basename(os.path.dirname(env))
        return os.path.basename(env) if parent == "envs" else "base"
    if project_dir and env.startswith(project_dir + os.sep):
        return os.path.relpath(env, project_dir)
    return tilde(env)


def tilde(path: str) -> str:
    return "~" + path[len(HOME):] if path.startswith(HOME + os.sep) else path


def _expand(value: str, project_dir: str = "") -> str:
    value = value.replace("$USER_HOME$", HOME)
    if project_dir:
        value = value.replace("$PROJECT_DIR$", project_dir)
    return os.path.expanduser(value)


def _config_dirs() -> List[str]:
    """PyCharm settings dirs, newest version first (Pro and CE alike)."""
    dirs = glob.glob(os.path.join(JETBRAINS_DIR, "PyCharm*"))

    def version(d):
        nums = re.findall(r"\d+", os.path.basename(d))
        return tuple(int(n) for n in nums)
    return sorted((d for d in dirs if os.path.isdir(d)), key=version, reverse=True)


def _parse(path: str) -> Optional[ET.Element]:
    try:
        return ET.parse(path).getroot()
    except (OSError, ET.ParseError):
        return None


def _sdk_table() -> Dict[str, str]:
    """Interpreter name -> python path, merged across PyCharm versions
    (newer versions win)."""
    table: Dict[str, str] = {}
    for d in reversed(_config_dirs()):
        root = _parse(os.path.join(d, "options", "jdk.table.xml"))
        if root is None:
            continue
        for jdk in root.iter("jdk"):
            name = jdk.find("name")
            home = jdk.find("homePath")
            if name is not None and home is not None:
                table[name.get("value", "")] = _expand(home.get("value", ""))
    return table


def _recent() -> Dict[str, int]:
    """Project dir -> last activation time (ms), across PyCharm versions."""
    seen: Dict[str, int] = {}
    for d in _config_dirs():
        root = _parse(os.path.join(d, "options", "recentProjects.xml"))
        if root is None:
            continue
        for entry in root.iter("entry"):
            key = entry.get("key", "")
            if not key or "$APPLICATION" in key:
                continue
            path = os.path.normpath(_expand(key))
            stamp = 0
            for opt in entry.iter("option"):
                if opt.get("name") == "activationTimestamp":
                    try:
                        stamp = int(opt.get("value", "0"))
                    except ValueError:
                        pass
            seen[path] = max(seen.get(path, 0), stamp)
    return seen


def _env_prefix(python: str) -> str:
    """.../envs/X/bin/python -> .../envs/X (the dir conda/venv activates)."""
    bindir = os.path.dirname(python)
    if os.path.basename(bindir) != "bin":
        return ""
    prefix = os.path.dirname(bindir)
    if (os.path.isdir(os.path.join(prefix, "conda-meta"))
            or os.path.isfile(os.path.join(bindir, "activate"))):
        return prefix
    return ""


def _project_env(project_dir: str, sdks: Dict[str, str]) -> str:
    root = _parse(os.path.join(project_dir, ".idea", "misc.xml"))
    if root is not None:
        for comp in root.iter("component"):
            if comp.get("name") == "ProjectRootManager":
                name = comp.get("project-jdk-name", "")
                python = sdks.get(name, "")
                prefix = _env_prefix(_expand(python, project_dir)) if python else ""
                if prefix:
                    return prefix
    # No interpreter recorded: a conda env named after the folder, if any.
    folder = os.path.basename(project_dir)
    for base in CONDA_BASES:
        candidate = os.path.join(base, "envs", folder)
        if os.path.isdir(os.path.join(candidate, "conda-meta")):
            return candidate
    # Or a project-local venv.
    for venv in (".venv", "venv"):
        candidate = os.path.join(project_dir, venv)
        if os.path.isfile(os.path.join(candidate, "bin", "activate")):
            return candidate
    return ""


def project_env(project_dir: str) -> str:
    """The env detected for one project ("" when there is none)."""
    return _project_env(project_dir, _sdk_table())


def shared_envs() -> List[str]:
    """Every env on this Mac a terminal could use, sorted by label.

    Conda's own list, the usual conda install folders (which catch envs that
    list has lost), and interpreters PyCharm knows about (which adds venvs).
    Envs deleted since they were recorded are left out.
    """
    found = []
    try:
        with open(CONDA_ENVS_FILE, encoding="utf-8") as f:
            found += [line.strip() for line in f]
    except (OSError, UnicodeDecodeError):
        pass
    for base in CONDA_BASES:
        found += [base] + glob.glob(os.path.join(base, "envs", "*"))
    found = [p for p in found
             if p and os.path.isdir(os.path.join(p, "conda-meta"))]
    # Project-relative interpreters don't start with "/"; local_envs finds them.
    found += [_env_prefix(py) for py in _sdk_table().values()
              if py.startswith("/") and os.path.exists(py)]
    unique = {os.path.normpath(p) for p in found if p}
    return sorted(unique, key=lambda p: (env_label(p).lower(), p))


def local_envs(project_dir: str) -> List[str]:
    """Virtualenvs directly inside a project folder (.venv, venv, ...)."""
    root = glob.escape(project_dir)
    found = (glob.glob(os.path.join(root, "*", "pyvenv.cfg"))
             + glob.glob(os.path.join(root, ".*", "pyvenv.cfg")))
    prefixes = [os.path.dirname(cfg) for cfg in found]
    return sorted(p for p in prefixes
                  if os.path.isfile(os.path.join(p, "bin", "activate")))


def discover() -> List[Project]:
    """Every project folder found, most recently used first.

    Sources: ~/PycharmProjects/*, plus anything PyCharm lists as recent that
    still exists on disk (projects kept elsewhere).
    """
    # macOS folders are case-insensitive, and PyCharm's recent list can spell
    # a folder differently from how it is on disk ("pythonProject1" for
    # "PythonProject1"), so paths are matched case-insensitively. The on-disk
    # spelling wins.
    recent: Dict[str, int] = {}
    for path, stamp in _recent().items():
        key = path.lower()
        recent[key] = max(recent.get(key, 0), stamp)
    paths: Dict[str, str] = {}
    try:
        for name in os.listdir(PROJECTS_DIR):
            full = os.path.normpath(os.path.join(PROJECTS_DIR, name))
            if os.path.isdir(full) and not name.startswith("."):
                paths[full.lower()] = full
    except OSError:
        pass
    for path in _recent():
        if path.lower() not in paths and os.path.isdir(path):
            paths[path.lower()] = path

    sdks = _sdk_table()
    projects = [Project(name=os.path.basename(p), path=p,
                        env=_project_env(p, sdks), last_used=recent.get(key, 0))
                for key, p in paths.items()]
    projects.sort(key=lambda p: (-p.last_used, p.name.lower()))
    return projects
