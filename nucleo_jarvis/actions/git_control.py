"""git_control.py — Control completo de Git y GitHub desde VIERNES.

Permite clonar repos, hacer commits, push, pull, branches, PRs, ver status, log, etc.
Usa el token de GitHub guardado en config/api_keys.json como "github_token"
para operaciones con la API de GitHub (PRs, crear repos, etc.).
Git local funciona sin token (solo necesita git instalado).
"""

import json
import subprocess
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_WORK_DIR = Path.home() / "Documents" / "GitHub"


def _api_file() -> Path:
    """Ruta canónica de api_keys.json (válida también empaquetado)."""
    try:
        from config.paths import api_keys_path
        return api_keys_path()
    except Exception:
        return BASE_DIR / "config" / "api_keys.json"


def _get_github_token():
    try:
        cfg = json.loads(_api_file().read_text(encoding="utf-8"))
        return cfg.get("github_token", "").strip()
    except Exception:
        return ""


def _get_work_dir(params):
    """Obtiene el directorio de trabajo para comandos git."""
    path = params.get("path", "").strip() or params.get("repo_path", "").strip()
    if path:
        p = Path(path)
        if p.exists():
            return str(p)
    return str(DEFAULT_WORK_DIR)


def _run_git(args, cwd=None):
    """Ejecuta un comando git y devuelve stdout o error."""
    try:
        result = subprocess.run(
            ["git"] + args,
            capture_output=True, text=True, timeout=30,
            cwd=cwd, encoding="utf-8"
        )
        if result.returncode == 0:
            return result.stdout.strip() or "OK"
        return f"Error: {result.stderr.strip() or result.stdout.strip()}"
    except FileNotFoundError:
        return "Error: git no esta instalado. Instala git desde https://git-scm.com"
    except subprocess.TimeoutExpired:
        return "Error: el comando tardo demasiado."
    except Exception as e:
        return f"Error: {e}"


def _github_api(method, endpoint, token, data=None):
    """Llama a la API de GitHub."""
    url = f"https://api.github.com{endpoint}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "JARVIS-AI",
    }
    if data:
        headers["Content-Type"] = "application/json"
    body = json.dumps(data).encode("utf-8") if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            # 204 No Content (DELETE exitoso)
            if resp.status == 204:
                return {"_status": 204}
            raw = resp.read().decode("utf-8")
            if not raw:
                return {"_status": resp.status}
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8"))
            return {"error": err.get("message", str(e))}
        except Exception:
            # Si el status es 204 o no tiene body, es exitoso
            if e.code == 204:
                return {"_status": 204}
            return {"error": f"HTTP {e.code}"}
    except Exception as e:
        return {"error": str(e)}


def git_control(parameters: dict, player=None) -> str:
    """Punto de entrada para la herramienta de Git/GitHub."""
    action = parameters.get("action", "status")

    try:
        if action == "clone":
            return _clone(parameters)
        elif action == "status":
            return _status(parameters)
        elif action == "add":
            return _add(parameters)
        elif action == "commit":
            return _commit(parameters)
        elif action == "push":
            return _push(parameters)
        elif action == "pull":
            return _pull(parameters)
        elif action == "log":
            return _log(parameters)
        elif action == "branches":
            return _branches(parameters)
        elif action == "checkout":
            return _checkout(parameters)
        elif action == "create_branch":
            return _create_branch(parameters)
        elif action == "merge":
            return _merge(parameters)
        elif action == "diff":
            return _diff(parameters)
        elif action == "create_repo":
            return _create_repo(parameters)
        elif action == "create_pr":
            return _create_pr(parameters)
        elif action == "list_repos":
            return _list_repos(parameters)
        elif action == "delete_repo":
            return _delete_repo(parameters)
        elif action == "list_prs":
            return _list_prs(parameters)
        elif action == "repo_info":
            return _repo_info(parameters)
        elif action == "list_issues":
            return _list_issues(parameters)
        elif action == "create_issue":
            return _create_issue(parameters)
        elif action == "list_files":
            return _list_files(parameters)
        elif action == "read_file":
            return _read_file(parameters)
        elif action == "edit_file" or action == "create_file":
            return _edit_file(parameters)
        elif action == "delete_file":
            return _delete_file(parameters)
        elif action == "init":
            return _init(parameters)
        elif action == "remote":
            return _remote(parameters)
        elif action == "stash":
            return _stash(parameters)
        else:
            return (f"Accion '{action}' no reconocida. Usa: clone, status, add, commit, "
                    f"push, pull, log, branches, checkout, create_branch, merge, diff, "
                    f"create_repo, delete_repo, create_pr, list_prs, repo_info, "
                    f"list_issues, create_issue, list_repos, init, remote, stash.")
    except Exception as e:
        return f"Error en git_control: {e}"


def _clone(params):
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito la URL o el nombre del repo (ej: 'user/repo' o URL completa)."
    # Si es formato user/repo, convertir a URL
    if not repo.startswith("http"):
        token = _get_github_token()
        if token:
            repo = f"https://{token}@github.com/{repo}.git"
        else:
            repo = f"https://github.com/{repo}.git"
    dest_dir = DEFAULT_WORK_DIR
    dest_dir.mkdir(parents=True, exist_ok=True)
    result = _run_git(["clone", repo], cwd=str(dest_dir))
    if "Error" not in result:
        return f"Repositorio clonado en {dest_dir}."
    return result


def _status(params):
    cwd = _get_work_dir(params)
    return _run_git(["status", "--short"], cwd=cwd) or "Directorio limpio, sin cambios."


def _add(params):
    cwd = _get_work_dir(params)
    files = params.get("files", ".").strip()
    return _run_git(["add", files], cwd=cwd)


def _commit(params):
    cwd = _get_work_dir(params)
    message = params.get("message", "").strip()
    if not message:
        return "Necesito un mensaje para el commit."
    result = _run_git(["add", "."], cwd=cwd)
    if "Error" in result and "fatal" in result.lower():
        return result
    return _run_git(["commit", "-m", message], cwd=cwd)


def _push(params):
    cwd = _get_work_dir(params)
    branch = params.get("branch", "").strip()
    args = ["push"]
    if branch:
        args += ["origin", branch]
    return _run_git(args, cwd=cwd)


def _pull(params):
    cwd = _get_work_dir(params)
    return _run_git(["pull"], cwd=cwd)


def _log(params):
    cwd = _get_work_dir(params)
    count = str(params.get("count", 5))
    return _run_git(["log", f"--oneline", f"-{count}"], cwd=cwd)


def _branches(params):
    cwd = _get_work_dir(params)
    local = _run_git(["branch"], cwd=cwd)
    return f"Branches:\n{local}"


def _checkout(params):
    cwd = _get_work_dir(params)
    branch = params.get("branch", "").strip()
    if not branch:
        return "Necesito el nombre del branch."
    return _run_git(["checkout", branch], cwd=cwd)


def _create_branch(params):
    cwd = _get_work_dir(params)
    branch = params.get("branch", "").strip()
    if not branch:
        return "Necesito el nombre del nuevo branch."
    result = _run_git(["checkout", "-b", branch], cwd=cwd)
    return result


def _merge(params):
    cwd = _get_work_dir(params)
    branch = params.get("branch", "").strip()
    if not branch:
        return "Necesito el nombre del branch a mergear."
    return _run_git(["merge", branch], cwd=cwd)


def _diff(params):
    cwd = _get_work_dir(params)
    result = _run_git(["diff", "--stat"], cwd=cwd)
    return result or "Sin diferencias."


def _init(params):
    cwd = _get_work_dir(params)
    Path(cwd).mkdir(parents=True, exist_ok=True)
    return _run_git(["init"], cwd=cwd)


def _remote(params):
    cwd = _get_work_dir(params)
    url = params.get("url", "").strip()
    if url:
        return _run_git(["remote", "add", "origin", url], cwd=cwd)
    return _run_git(["remote", "-v"], cwd=cwd)


def _stash(params):
    cwd = _get_work_dir(params)
    sub = params.get("sub_action", "save").strip()
    if sub == "pop":
        return _run_git(["stash", "pop"], cwd=cwd)
    elif sub == "list":
        return _run_git(["stash", "list"], cwd=cwd)
    return _run_git(["stash"], cwd=cwd)


# --- Funciones de GitHub API ---

def _create_repo(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token en config/api_keys.json para crear repos."
    name = params.get("repo", "").strip() or params.get("name", "").strip()
    if not name:
        return "Necesito el nombre del repositorio."
    private = params.get("private", True)
    data = {"name": name, "private": private}
    desc = params.get("description", "").strip()
    if desc:
        data["description"] = desc
    result = _github_api("POST", "/user/repos", token, data)
    if "error" in result:
        return f"Error: {result['error']}"
    return f"Repositorio '{result.get('full_name', name)}' creado. URL: {result.get('html_url', '')}"


def _create_pr(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token para crear Pull Requests."
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito el repo en formato 'user/repo'."
    title = params.get("title", "").strip()
    if not title:
        return "Necesito el titulo del PR."
    head = params.get("head", "").strip() or params.get("branch", "").strip()
    base = params.get("base", "main").strip()
    if not head:
        return "Necesito el branch de origen (head)."
    data = {"title": title, "head": head, "base": base}
    body = params.get("body", "").strip()
    if body:
        data["body"] = body
    result = _github_api("POST", f"/repos/{repo}/pulls", token, data)
    if "error" in result:
        return f"Error: {result['error']}"
    return f"PR creado: #{result.get('number', '?')} — {result.get('html_url', '')}"


def _list_repos(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token para listar repos."
    result = _github_api("GET", "/user/repos?sort=updated&per_page=10", token)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    if not isinstance(result, list):
        return "Respuesta inesperada de GitHub."
    lines = ["Tus repositorios recientes:"]
    for r in result[:10]:
        vis = "privado" if r.get("private") else "publico"
        lines.append(f"  {r['full_name']} ({vis}) — {r.get('description', '') or 'sin descripcion'}")
    return "\n".join(lines)


def _delete_repo(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token para eliminar repos."
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito el repo en formato 'user/repo'."
    if not params.get("confirm"):
        return f"ATENCION: Esto eliminara permanentemente '{repo}' y todo su contenido. Para confirmar, repeti con confirm=true."
    result = _github_api("DELETE", f"/repos/{repo}", token)
    if isinstance(result, dict) and result.get("_status") == 204:
        return f"Repositorio '{repo}' eliminado permanentemente."
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    return f"Repositorio '{repo}' eliminado."


def _list_prs(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token para listar PRs."
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito el repo en formato 'user/repo'."
    state = params.get("state", "open")
    result = _github_api("GET", f"/repos/{repo}/pulls?state={state}&per_page=10", token)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    if not isinstance(result, list) or len(result) == 0:
        return f"No hay PRs {state} en {repo}."
    lines = [f"Pull Requests ({state}) en {repo}:"]
    for pr in result[:10]:
        lines.append(f"  #{pr['number']} [{pr['state']}] {pr['title']} — by {pr['user']['login']}")
    return "\n".join(lines)


def _repo_info(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token."
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito el repo en formato 'user/repo'."
    result = _github_api("GET", f"/repos/{repo}", token)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    r = result
    vis = "Privado" if r.get("private") else "Publico"
    return (
        f"Repo: {r.get('full_name', '?')}\n"
        f"Descripcion: {r.get('description') or '—'}\n"
        f"Visibilidad: {vis}\n"
        f"Estrellas: {r.get('stargazers_count', 0)} | Forks: {r.get('forks_count', 0)}\n"
        f"Branch default: {r.get('default_branch', 'main')}\n"
        f"Lenguaje: {r.get('language') or '—'}\n"
        f"URL: {r.get('html_url', '')}"
    )


def _list_issues(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token."
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito el repo en formato 'user/repo'."
    result = _github_api("GET", f"/repos/{repo}/issues?state=open&per_page=10", token)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    if not isinstance(result, list) or len(result) == 0:
        return f"No hay issues abiertos en {repo}."
    lines = [f"Issues abiertos en {repo}:"]
    for issue in result[:10]:
        if issue.get("pull_request"):
            continue  # skip PRs
        labels = ", ".join(l["name"] for l in issue.get("labels", []))
        lab_str = f" [{labels}]" if labels else ""
        lines.append(f"  #{issue['number']} {issue['title']}{lab_str}")
    return "\n".join(lines) if len(lines) > 1 else f"No hay issues abiertos en {repo}."


def _create_issue(params):
    token = _get_github_token()
    if not token:
        return "Necesito el github_token."
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito el repo en formato 'user/repo'."
    title = params.get("title", "").strip()
    if not title:
        return "Necesito el titulo del issue."
    data = {"title": title}
    body = params.get("body", "").strip() or params.get("description", "").strip() or params.get("message", "").strip()
    if body:
        data["body"] = body
    result = _github_api("POST", f"/repos/{repo}/issues", token, data)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    return f"Issue creado: #{result.get('number', '?')} — {result.get('html_url', '')}"


# --- Funciones de contenido de repositorio (GitHub API) ---

def _list_files(params):
    """Lista archivos y carpetas de un repo en GitHub."""
    token = _get_github_token()
    if not token:
        return "Necesito el github_token."
    repo = params.get("repo", "").strip()
    if not repo:
        return "Necesito el repo en formato 'user/repo'."
    path = params.get("file_path", "").strip()
    branch = params.get("branch", "").strip()
    endpoint = f"/repos/{repo}/contents/{path}"
    if branch:
        endpoint += f"?ref={branch}"
    result = _github_api("GET", endpoint, token)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    if isinstance(result, dict) and result.get("type") == "file":
        return f"Es un archivo: {result.get('name')} ({result.get('size', 0)} bytes)"
    if not isinstance(result, list):
        return "No se pudo listar el contenido."
    lines = [f"Contenido de {repo}/{path or '(raiz)'}:"]
    for item in result:
        tipo = "DIR " if item["type"] == "dir" else "    "
        lines.append(f"  {tipo}{item['name']}")
    return "\n".join(lines)


def _read_file(params):
    """Lee el contenido de un archivo de un repo en GitHub."""
    token = _get_github_token()
    if not token:
        return "Necesito el github_token."
    repo = params.get("repo", "").strip()
    file_path = params.get("file_path", "").strip()
    if not repo or not file_path:
        return "Necesito repo ('user/repo') y file_path (ruta del archivo)."
    branch = params.get("branch", "").strip()
    endpoint = f"/repos/{repo}/contents/{file_path}"
    if branch:
        endpoint += f"?ref={branch}"
    result = _github_api("GET", endpoint, token)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    if not isinstance(result, dict) or result.get("type") != "file":
        return "No es un archivo o no se encontro."
    import base64
    try:
        content = base64.b64decode(result.get("content", "")).decode("utf-8", errors="replace")
        return f"Archivo: {file_path}\n---\n{content[:3000]}"
    except Exception as e:
        return f"Error decodificando: {e}"


def _edit_file(params):
    """Crea o edita un archivo en un repo de GitHub directamente."""
    token = _get_github_token()
    if not token:
        return "Necesito el github_token."
    repo = params.get("repo", "").strip()
    file_path = params.get("file_path", "").strip()
    content = params.get("content", "").strip()
    message = params.get("message", "").strip() or f"Update {file_path} via VIERNES"
    if not repo or not file_path:
        return "Necesito repo ('user/repo') y file_path."
    if not content:
        return "Necesito el content (contenido del archivo)."

    import base64
    branch = params.get("branch", "").strip()

    # Ver si el archivo ya existe (para obtener su SHA)
    endpoint = f"/repos/{repo}/contents/{file_path}"
    if branch:
        endpoint += f"?ref={branch}"
    existing = _github_api("GET", endpoint, token)
    sha = None
    if isinstance(existing, dict) and existing.get("sha"):
        sha = existing["sha"]

    # Crear/actualizar
    data = {
        "message": message,
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
    }
    if sha:
        data["sha"] = sha
    if branch:
        data["branch"] = branch

    put_endpoint = f"/repos/{repo}/contents/{file_path}"
    result = _github_api("PUT", put_endpoint, token, data)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    if isinstance(result, dict) and result.get("content"):
        action_str = "actualizado" if sha else "creado"
        return f"Archivo '{file_path}' {action_str} en {repo}. URL: {result['content'].get('html_url', '')}"
    return "Archivo guardado."


def _delete_file(params):
    """Elimina un archivo de un repo en GitHub."""
    token = _get_github_token()
    if not token:
        return "Necesito el github_token."
    repo = params.get("repo", "").strip()
    file_path = params.get("file_path", "").strip()
    message = params.get("message", "").strip() or f"Delete {file_path} via VIERNES"
    if not repo or not file_path:
        return "Necesito repo y file_path."

    branch = params.get("branch", "").strip()
    # Obtener SHA del archivo
    endpoint = f"/repos/{repo}/contents/{file_path}"
    if branch:
        endpoint += f"?ref={branch}"
    existing = _github_api("GET", endpoint, token)
    if isinstance(existing, dict) and "error" in existing:
        return f"Error: {existing['error']}"
    sha = existing.get("sha")
    if not sha:
        return "No se encontro el archivo."

    data = {"message": message, "sha": sha}
    if branch:
        data["branch"] = branch
    result = _github_api("DELETE", f"/repos/{repo}/contents/{file_path}", token, data)
    if isinstance(result, dict) and "error" in result:
        return f"Error: {result['error']}"
    return f"Archivo '{file_path}' eliminado de {repo}."
