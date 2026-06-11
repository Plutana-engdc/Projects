import os
import sys
import json
import zipfile
import tarfile
import platform
import subprocess
import shutil
import tempfile
from pathlib import Path
from urllib.request import urlretrieve, urlopen, Request
from urllib.error import URLError
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

BASE_DIR = Path.cwd() / "minecraft_instances"
JAVA_BASE_DIR = Path.cwd() / "java_runtimes"
MANIFEST_URL = "https://launchermeta.mojang.com/mc/game/version_manifest_v2.json"
ADOPTIUM_API = "https://api.adoptium.net/v3/binary/latest/{version}/ga/{os}/{arch}/jdk/hotspot/normal/eclipse"

MAX_WORKERS = 8
download_pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
download_lock = threading.Lock()
total_tasks = 0
completed_tasks = 0

def get_os_arch():
    system = platform.system().lower()
    if system == "windows":
        os_name = "windows"
    elif system == "darwin":
        os_name = "mac"
    elif system == "linux":
        os_name = "linux"
    else:
        raise OSError(f"Unsupported OS: {system}")

    machine = platform.machine().lower()
    if machine in ("amd64", "x86_64"):
        arch = "x64"
    elif machine == "aarch64":
        arch = "aarch64"
    else:
        arch = "x64"
    return os_name, arch

def download_file(url, dest_path, desc="Downloading", skip_existing=True):
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if skip_existing and dest_path.exists():
        try:
            head_req = Request(url, method='HEAD', headers={'User-Agent': 'Mozilla/5.0'})
            with urlopen(head_req) as resp:
                expected_size = int(resp.headers.get('Content-Length', 0))
            if expected_size > 0 and dest_path.stat().st_size == expected_size:
                print(f"\r{desc}: already exists (size matches) -> skipped")
                return
        except Exception:
            print(f"\r{desc}: already exists -> skipped")
            return

    class Progress:
        def __init__(self):
            self.last_reported = 0
        def __call__(self, blocks, block_size, total_size):
            if total_size <= 0:
                return
            percent = int(blocks * block_size * 100 / total_size)
            if percent - self.last_reported >= 5 or percent == 100:
                self.last_reported = percent
                print(f"\r{desc}: {percent}%", end="", flush=True)
                if percent == 100:
                    print()

    try:
        req = Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'})
        with urlopen(req) as response:
            with open(dest_path, 'wb') as out_file:
                total_size = int(response.headers.get('Content-Length', 0))
                block_size = 8192
                downloaded = 0
                progress = Progress()
                while True:
                    chunk = response.read(block_size)
                    if not chunk:
                        break
                    out_file.write(chunk)
                    downloaded += len(chunk)
                    if total_size > 0:
                        percent = int(downloaded * 100 / total_size)
                        if percent - progress.last_reported >= 5 or percent == 100:
                            progress.last_reported = percent
                            print(f"\r{desc}: {percent}%", end="", flush=True)
                            if percent == 100:
                                print()
    except Exception as e:
        print(f"\nFailed to download {url}: {e}")
        raise

def download_file_parallel(url, dest_path, desc=""):
    global completed_tasks, total_tasks
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    if dest_path.exists():
        with download_lock:
            completed_tasks += 1
            print(f"\r[{completed_tasks}/{total_tasks}] {desc} already exists", end="", flush=True)
        return

    try:
        req = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urlopen(req) as response:
            with open(dest_path, 'wb') as out_file:
                shutil.copyfileobj(response, out_file)
        with download_lock:
            completed_tasks += 1
            print(f"\r[{completed_tasks}/{total_tasks}] {desc} downloaded", end="", flush=True)
    except Exception as e:
        with download_lock:
            completed_tasks += 1
            print(f"\r[{completed_tasks}/{total_tasks}] FAILED: {desc} ({e})", flush=True)

def get_manifest():
    req = Request(MANIFEST_URL, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req) as resp:
        return json.loads(resp.read().decode())

def get_version_json(version_url):
    req = Request(version_url, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req) as resp:
        return json.loads(resp.read().decode())

def version_exists(version_id, manifest):
    for v in manifest["versions"]:
        if v["id"] == version_id:
            return v["url"]
    return None

def determine_java_major(mc_version):
    parts = mc_version.split('.')
    try:
        if parts[0] == "1":
            minor = int(parts[1]) if len(parts) > 1 else 0
            return 8 if minor < 17 else 17
        elif int(parts[0]) >= 2:
            return 17
        else:
            return 8
    except (ValueError, IndexError):
        return 17

def install_java(java_version, target_dir):
    target_dir = Path(target_dir)
    if target_dir.exists() and any(target_dir.iterdir()):
        print(f"Java {java_version} already installed at {target_dir}")
        return

    print(f"Downloading Java {java_version}...")
    os_name, arch = get_os_arch()
    url = ADOPTIUM_API.format(version=java_version, os=os_name, arch=arch)

    with tempfile.NamedTemporaryFile(delete=False, suffix=".zip" if os_name=="windows" else ".tar.gz") as tmp:
        tmp_path = Path(tmp.name)
    try:
        download_file(url, tmp_path, desc=f"Java {java_version} download")
        print(f"Extracting Java to {target_dir}...")
        target_dir.mkdir(parents=True, exist_ok=True)
        if os_name == "windows":
            with zipfile.ZipFile(tmp_path, 'r') as zip_ref:
                zip_ref.extractall(target_dir)
            extracted = [p for p in target_dir.iterdir() if p.is_dir() and "jdk" in p.name.lower()]
            if extracted:
                for item in extracted[0].iterdir():
                    shutil.move(str(item), str(target_dir / item.name))
                shutil.rmtree(extracted[0])
        else:
            with tarfile.open(tmp_path, 'r:gz') as tar_ref:
                tar_ref.extractall(target_dir)
            extracted = [p for p in target_dir.iterdir() if p.is_dir() and "jdk" in p.name.lower()]
            if extracted:
                for item in extracted[0].iterdir():
                    shutil.move(str(item), str(target_dir / item.name))
                shutil.rmtree(extracted[0])
    finally:
        tmp_path.unlink(missing_ok=True)

    java_exe = find_java_executable(target_dir)
    if not java_exe:
        raise RuntimeError(f"Java installation failed: no executable found in {target_dir}")
    print(f"Java {java_version} ready at {java_exe}")

def find_java_executable(java_home):
    java_home = Path(java_home)
    if platform.system() == "Windows":
        exe = java_home / "bin" / "java.exe"
    else:
        exe = java_home / "bin" / "java"
    return exe if exe.exists() and os.access(exe, os.X_OK) else None

def download_libraries(version_json, libraries_dir, natives_dir):
    libraries_dir = Path(libraries_dir)
    natives_dir = Path(natives_dir)
    natives_dir.mkdir(parents=True, exist_ok=True)

    tasks = []
    native_jars = []

    for lib in version_json.get("libraries", []):
        rules = lib.get("rules")
        if rules:
            allow = False
            for rule in rules:
                if rule["action"] == "allow":
                    if "os" not in rule:
                        allow = True
                    else:
                        os_name = rule["os"].get("name")
                        if os_name and os_name.lower() == platform.system().lower():
                            allow = True
                elif rule["action"] == "disallow" and allow:
                    if "os" in rule and rule["os"].get("name", "").lower() == platform.system().lower():
                        allow = False
            if not allow:
                continue

        downloads = lib.get("downloads")
        if not downloads:
            continue

        artifact = downloads.get("artifact")
        if artifact:
            url = artifact["url"]
            path = libraries_dir / artifact["path"]
            if not path.exists():
                tasks.append((url, path, f"lib/{artifact['path']}"))

        classifiers = downloads.get("classifiers")
        if classifiers:
            os_arch = platform.system().lower()
            native_key = None
            if os_arch == "windows":
                native_key = "natives-windows"
            elif os_arch == "darwin":
                native_key = "natives-macos"
            elif os_arch == "linux":
                native_key = "natives-linux"
            if native_key and native_key in classifiers:
                native = classifiers[native_key]
                native_url = native["url"]
                native_path = libraries_dir / native["path"]
                if not native_path.exists():
                    tasks.append((native_url, native_path, f"native/{native['path']}"))
                native_jars.append(native_path)

    global total_tasks, completed_tasks
    total_tasks = len(tasks)
    completed_tasks = 0
    if total_tasks > 0:
        print(f"\nDownloading {total_tasks} library files in parallel...")
        futures = []
        for url, path, desc in tasks:
            futures.append(download_pool.submit(download_file_parallel, url, path, desc))
        for f in as_completed(futures):
            try:
                f.result()
            except Exception as e:
                print(f"Library download error: {e}")
        print(f"\nAll libraries checked/downloaded.")

    for native_jar in native_jars:
        if native_jar.exists():
            print(f"Extracting natives from {native_jar.name}...")
            with zipfile.ZipFile(native_jar, 'r') as zip_ref:
                zip_ref.extractall(natives_dir)

def download_client(version_json, versions_dir, version_id):
    client_info = version_json["downloads"]["client"]
    client_url = client_info["url"]
    client_path = versions_dir / version_id / f"{version_id}.jar"
    client_path.parent.mkdir(parents=True, exist_ok=True)
    if not client_path.exists():
        download_file(client_url, client_path, desc="Minecraft client")
    else:
        print("Minecraft client jar already exists.")
    return client_path

def download_assets(version_json, assets_dir):
    assets_dir = Path(assets_dir)
    assets_index_url = version_json["assetIndex"]["url"]
    index_path = assets_dir / "indexes" / f"{version_json['assetIndex']['id']}.json"
    if not index_path.exists():
        print("Downloading assets index...")
        download_file(assets_index_url, index_path, desc="Assets index")
    else:
        print("Assets index already exists.")

    with open(index_path, 'r') as f:
        index_data = json.load(f)

    objects = index_data["objects"]
    missing = []
    for name, info in objects.items():
        hash_val = info["hash"]
        obj_path = assets_dir / "objects" / hash_val[:2] / hash_val
        if not obj_path.exists():
            url = f"https://resources.download.minecraft.net/{hash_val[:2]}/{hash_val}"
            missing.append((url, obj_path, f"asset/{hash_val}"))

    if not missing:
        print("All assets already present.")
        return

    global total_tasks, completed_tasks
    total_tasks = len(missing)
    completed_tasks = 0
    print(f"\nDownloading {total_tasks} missing assets with {MAX_WORKERS} threads...")

    futures = []
    for url, path, desc in missing:
        path.parent.mkdir(parents=True, exist_ok=True)
        futures.append(download_pool.submit(download_file_parallel, url, path, desc))

    for f in as_completed(futures):
        f.result()
    print(f"\nAll assets downloaded.")

def launch_minecraft(version_id, java_exe, game_dir, client_jar, libraries_dir, natives_dir, version_json):
    classpath_entries = [client_jar]
    libs = list(Path(libraries_dir).rglob("*.jar"))
    classpath_entries.extend(libs)
    classpath = os.pathsep.join(str(p) for p in classpath_entries)

    main_class = version_json.get("mainClass", "net.minecraft.client.Minecraft")

    if "arguments" in version_json:
        jvm_args = []
        for arg in version_json["arguments"].get("jvm", []):
            if isinstance(arg, dict):
                continue
            jvm_args.append(arg.replace("${natives_directory}", str(natives_dir))
                             .replace("${launcher_name}", "Pluto-Craft-Simple")
                             .replace("${launcher_version}", "1.0")
                             .replace("${classpath}", classpath)
                             .replace("${library_directory}", str(libraries_dir)))
    else:
        jvm_args = [
            f"-Djava.library.path={natives_dir}",
            "-cp", classpath
        ]

    if "arguments" in version_json:
        game_args = []
        for arg in version_json["arguments"].get("game", []):
            if isinstance(arg, dict):
                continue
            game_args.append(arg.replace("${version_name}", version_id)
                             .replace("${assets_root}", str(game_dir / "assets"))
                             .replace("${game_directory}", str(game_dir))
                             .replace("${assets_index_name}", version_json.get("assetIndex", {}).get("id", "legacy"))
                             .replace("${version_type}", version_json.get("type", "release"))
                             .replace("${auth_player_name}", "Player")
                             .replace("${auth_uuid}", "00000000-0000-0000-0000-000000000000")
                             .replace("${auth_access_token}", "0")
                             .replace("${user_type}", "legacy")
                             .replace("${user_properties}", "{}"))
    else:
        game_args = [
            "--username", "Player",
            "--session", "0",
            "--gameDir", str(game_dir),
            "--assetsDir", str(game_dir / "assets"),
            "--assetIndex", version_json.get("assetIndex", {}).get("id", "legacy"),
            "--version", version_id,
            "--accessToken", "0",
            "--userProperties", "{}",
            "--userType", "legacy"
        ]

    command = [str(java_exe)] + jvm_args + [main_class] + game_args
    print("\nLaunching Pluto-Craft-Simple...")
    print("Command:", " ".join(command))
    subprocess.run(command)

def main():
    print("=== Pluto-Craft-Simple Launcher ===")
    manifest = get_manifest()
    version_ids = [v["id"] for v in manifest["versions"]]

    while True:
        version = input(f"\nEnter Minecraft version (e.g., 1.20.4, 1.8.9): ").strip()
        version_url = version_exists(version, manifest)
        if version_url is None:
            print(f"'{version}' not found. Available versions: {version_ids[:10]}... (and many more)")
            continue
        break

    print(f"\nSelected version: {version}")
    instance_dir = BASE_DIR / version
    libraries_dir = instance_dir / "libraries"
    natives_dir = instance_dir / "natives"
    assets_dir = instance_dir / "assets"
    versions_dir = instance_dir / "versions"

    for d in [libraries_dir, natives_dir, assets_dir, versions_dir]:
        d.mkdir(parents=True, exist_ok=True)

    print("Fetching version details...")
    version_json = get_version_json(version_url)

    java_major = determine_java_major(version)
    java_target = JAVA_BASE_DIR / f"java{java_major}"
    java_exe = find_java_executable(java_target)
    if not java_exe:
        print(f"Java {java_major} not found or incomplete. Downloading...")
        install_java(java_major, java_target)
        java_exe = find_java_executable(java_target)
        if not java_exe:
            print("Failed to install Java. Please install manually.")
            sys.exit(1)

    print(f"Using Java: {java_exe}")

    print("Checking libraries...")
    download_libraries(version_json, libraries_dir, natives_dir)

    client_jar = download_client(version_json, versions_dir, version)

    download_assets(version_json, assets_dir)

    download_pool.shutdown(wait=True)

    launch_minecraft(version, java_exe, instance_dir, client_jar, libraries_dir, natives_dir, version_json)

if __name__ == "__main__":
    main()
