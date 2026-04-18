import hashlib
import shutil
import time
import zipfile
import re
from pathlib import Path

import requests
from difflib import SequenceMatcher


BASE_URL = "https://mineru.net/api/v4"
POLL_INTERVAL = 60


def get_headers(token: str):
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def normalize_text(text: str) -> str:
    text = text.lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_text(a), normalize_text(b)).ratio()


def sanitize_filename(filename: str, max_stem_len: int = 32) -> str:
    path = Path(filename)
    stem = path.stem.replace(" ", "_")
    stem = stem[:max_stem_len]
    return f"{stem}{path.suffix}"


def generate_data_id(file_path: Path) -> str:
    raw = str(file_path.resolve()).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:24]


def parse_bib_file(bib_path: str):
    bib_entries = []

    content = Path(bib_path).read_text(encoding="utf-8")

    pattern = re.compile(
        r"@\w+\{([^,]+),.*?title\s*=\s*\{(.*?)\}", re.DOTALL | re.IGNORECASE
    )

    for match in pattern.finditer(content):
        key = match.group(1).strip()
        title = match.group(2).strip()
        bib_entries.append((key, title))

    return bib_entries


def find_best_bib_key(filename: str, bib_entries: list, threshold=0.90):
    best_key = None
    best_score = 0

    for key, title in bib_entries:
        score = similarity(Path(filename).stem, title)
        if score > best_score:
            best_score = score
            best_key = key

    if best_score >= threshold:
        return best_key

    return None


def collect_local_files(folder_path: str, bib_path: str):
    bib_entries = parse_bib_file(bib_path)

    files_payload = []
    local_files = []

    for file_path in Path(folder_path).iterdir():
        if not file_path.is_file():
            continue

        matched_key = find_best_bib_key(file_path.name, bib_entries)

        if matched_key:
            safe_name = f"{matched_key}{file_path.suffix.lower()}"
        else:
            safe_name = sanitize_filename(file_path.name)

        data_id = generate_data_id(file_path)

        files_payload.append({"name": safe_name, "data_id": data_id})

        local_files.append(
            {"path": file_path, "safe_name": safe_name, "data_id": data_id}
        )

    if not files_payload:
        raise ValueError("No files found in folder")

    return files_payload, local_files


def request_upload_urls(files_payload, token):
    url = f"{BASE_URL}/file-urls/batch"

    payload = {"files": files_payload, "model_version": "vlm"}

    response = requests.post(url, headers=get_headers(token), json=payload)
    response.raise_for_status()

    result = response.json()

    if result["code"] != 0:
        raise RuntimeError(result["msg"])

    return result["data"]["batch_id"], result["data"]["file_urls"]


def upload_files(local_files, upload_urls):
    for file_info, upload_url in zip(local_files, upload_urls):
        with open(file_info["path"], "rb") as f:
            response = requests.put(upload_url, data=f)

        if response.status_code not in (200, 201):
            raise RuntimeError(f"Upload failed for {file_info['path'].name}")

        print(f"Uploaded: {file_info['safe_name']}")


def check_batch_status(batch_id, token):
    url = f"{BASE_URL}/extract-results/batch/{batch_id}"

    response = requests.get(url, headers=get_headers(token))
    response.raise_for_status()

    result = response.json()

    if result["code"] != 0:
        raise RuntimeError(result["msg"])

    return result["data"]["extract_result"]


def download_result(zip_url, output_path):
    response = requests.get(zip_url, stream=True)
    response.raise_for_status()

    with open(output_path, "wb") as f:
        for chunk in response.iter_content(8192):
            if chunk:
                f.write(chunk)


def extract_zip(zip_path: Path):
    extract_dir = zip_path.with_suffix("")
    extract_dir.mkdir(exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    return extract_dir


def collect_markdown_files(results_dir: Path):
    md_dir = results_dir.parent / "references_md"
    md_dir.mkdir(exist_ok=True)

    for extracted_dir in results_dir.iterdir():
        if not extracted_dir.is_dir():
            continue

        full_md = extracted_dir / "full.md"

        if full_md.exists():
            target = md_dir / f"{extracted_dir.name}.md"
            shutil.copy2(full_md, target)
            print(f"Copied: {target}")


def poll_until_complete(batch_id, token, output_dir):
    completed = set()

    while True:
        results = check_batch_status(batch_id, token)
        all_finished = True

        for item in results:
            file_name = item["file_name"]
            state = item["state"]

            if file_name in completed:
                continue

            print(f"{file_name}: {state}")

            if state == "done":
                zip_path = output_dir / f"{Path(file_name).stem}.zip"

                download_result(item["full_zip_url"], zip_path)
                extract_zip(zip_path)

                completed.add(file_name)

            elif state == "failed":
                completed.add(file_name)
                print(f"Failed: {file_name}")

            else:
                all_finished = False

        if all_finished:
            break

        print(f"Waiting {POLL_INTERVAL} seconds...")
        time.sleep(POLL_INTERVAL)


def main(folder_path: str, bib_path: str, token: str):
    output_dir = Path(folder_path) / "mineru_results"
    output_dir.mkdir(exist_ok=True)

    files_payload, local_files = collect_local_files(folder_path, bib_path)

    batch_id, upload_urls = request_upload_urls(files_payload, token)

    upload_files(local_files, upload_urls)

    poll_until_complete(batch_id, token, output_dir)

    collect_markdown_files(output_dir)

    print("All files processed.")


if __name__ == "__main__":
    folder_path = "path/to/your/references/folder"
    token = "your_mineru_api_token"
    bib_path = "path/to/your/references.bib"

    main(folder_path, bib_path, token)
