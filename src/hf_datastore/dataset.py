"""Dataset storage: per-commit Hugging Face dataset functions.

Port of Wrdler ``wrdler/modules/storage.py`` version 0.1.10 (the dataset read,
write, upload and listing helpers). Behavior and error contract are unchanged.
There is no routing logic here: :mod:`hf_datastore.backend` decides which backend
a call uses and calls these functions directly.

Changes from the copied module:
- Settings come from :mod:`hf_datastore.config` instead of ``wrdler.modules.constants``.
- ``RepoReadError`` and ``STORAGE_UNAVAILABLE_USER_MSG`` live in :mod:`hf_datastore.errors`.
- The library no longer calls ``logging.basicConfig``.
- ``upload_files_to_repo`` calls the permalink and shortener helpers through lazy
  imports (they live in :mod:`hf_datastore.permalink` and :mod:`hf_datastore.shortener`).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from typing import Any, Dict, List, Tuple, Union

from huggingface_hub import HfApi, hf_hub_download, upload_folder
from huggingface_hub.hf_api import RepoFile, RepoFolder
from huggingface_hub.utils import EntryNotFoundError, RepositoryNotFoundError

from .config import get_settings, get_token, tmp_dir
from .errors import STORAGE_UNAVAILABLE_USER_MSG, RepoReadError

logger = logging.getLogger(__name__)

__all__ = [
    "STORAGE_UNAVAILABLE_USER_MSG",
    "RepoReadError",
    "_get_files_from_repo",
    "_get_json_from_repo",
    "_get_text_from_repo",
    "_list_repo_files_in_folder",
    "_list_repo_folders",
    "_upload_json_to_repo",
    "_upload_text_to_repo",
    "upload_files_to_repo",
]

def upload_files_to_repo(
    files: List[Any],
    repo_id: str,
    folder_name: str,
    create_permalink: bool = False,
    repo_type: str = "dataset",
    permalink_viewer_url: str = "surn-3d-viewer.hf.space"
) -> Union[Dict[str, Any], List[Tuple[Any, str]]]:
    """
    Uploads multiple files to a Hugging Face repository using a batch upload approach via upload_folder.

    Parameters:
        files (list): A list of file paths (str) to upload.
        repo_id (str): The repository ID on Hugging Face for storage, e.g. "Surn/Storage".
        folder_name (str): The subfolder within the repository where files will be saved.
        create_permalink (bool): If True and if exactly three files are uploaded (1 model and 2 images),
                                 returns a single permalink to the project with query parameters.
                                 Otherwise, returns individual permalinks for each file.
        repo_type (str): Repository type ("space", "dataset", etc.). Default is "dataset".
        permalink_viewer_url (str): The base viewer URL.

    Returns:
        Union[Dict[str, Any], List[Tuple[Any, str]]]:
            If create_permalink is True and files match the criteria:
                dict: {
                    "response": <upload response>,
                    "permalink": <full_permalink URL>,
                    "short_permalink": <shortened permalink URL>
                }
            Otherwise:
                list: A list of tuples (response, permalink) for each file.
    """
    logger.info(f"📤 Starting batch upload to repository: {repo_id}")
    logger.debug(f"📁 Target folder: {folder_name}")
    logger.debug(f"🔗 Create permalink: {create_permalink}")

    valid_files = []
    permalink_short = None

    # Ensure folder_name does not have a trailing slash.
    folder_name = folder_name.rstrip("/")

    # Filter for valid files based on allowed extensions.
    logger.debug("🔍 Filtering valid files...")
    for f in files:
        file_name = f if isinstance(f, str) else f.name if hasattr(f, "name") else None
        if file_name is None:
            continue
        ext = os.path.splitext(file_name)[1].lower()
        if ext in get_settings().upload_file_types:
            valid_files.append(f)
            logger.debug(f"✅ Valid file: {os.path.basename(file_name)}")
        else:
            logger.debug(f"⚠️ Skipped file with invalid extension: {os.path.basename(file_name)}")

    logger.info(f"📊 Found {len(valid_files)} valid files out of {len(files)} total")

    if not valid_files:
        logger.warning("⚠️ No valid files to upload")
        if create_permalink:
            return {
                "response": "No valid files to upload.",
                "permalink": None,
                "short_permalink": None
            }
        return []

    # Create a temporary directory and copy valid files
    logger.debug("📁 Creating temporary directory for batch upload...")
    with tempfile.TemporaryDirectory(dir=get_settings().tmpdir or "/tmp") as temp_dir:
        for file_path in valid_files:
            filename = os.path.basename(file_path)
            dest_path = os.path.join(temp_dir, filename)
            shutil.copy(file_path, dest_path)
            logger.debug(f"📄 Copied: {filename}")

        logger.info("🚀 Starting batch upload to Hugging Face...")
        # Batch upload all files in the temporary folder.
        try:
            response = upload_folder(
                folder_path=temp_dir,
                repo_id=repo_id,
                repo_type=repo_type,
                path_in_repo=folder_name,
                commit_message="Batch upload files",
                token=get_token(),
            )
            logger.info("✅ Batch upload completed successfully")
        except Exception as e:
            logger.error(f"❌ Batch upload failed: {e}")
            return {"response": f"Upload failed: {e}", "permalink": None, "short_permalink": None} if create_permalink else []

    # Construct external URLs for each uploaded file.
    base_url_external = f"https://huggingface.co/datasets/{repo_id}/resolve/main/{folder_name}"
    individual_links = []
    for file_path in valid_files:
        filename = os.path.basename(file_path)
        link = f"{base_url_external}/{filename}"
        individual_links.append(link)
        logger.debug(f"🔗 Generated link: {link}")

    # Handle permalink creation if requested
    if create_permalink:
        logger.info("🔗 Attempting to create permalink...")
        from .permalink import generate_permalink

        permalink = generate_permalink(valid_files, base_url_external, permalink_viewer_url)
        if permalink:
            logger.info(f"✅ Generated permalink: {permalink}")
            logger.debug("🔗 Creating short URL...")
            from .shortener import gen_full_url_dataset as gen_full_url

            settings = get_settings()
            status, short_id = gen_full_url(
                full_url=permalink,
                repo_id=settings.hf_repo_id,
                json_file=settings.shortener_json_file
            )
            if status in ["created_short", "success_retrieved_short", "exists_match"]:
                permalink_short = f"https://{permalink_viewer_url}/?sid={short_id}"
                logger.info(f"✅ Created short permalink: {permalink_short}")
            else:
                permalink_short = None
                logger.warning(f"⚠️ URL shortening failed: {status} for {permalink}")

            return {
                "response": response,
                "permalink": permalink,
                "short_permalink": permalink_short
            }
        else:
            logger.warning("⚠️ Permalink generation failed (criteria not met)")
            return {
                "response": response,
                "permalink": None,
                "short_permalink": None
            }

    # Return individual tuples for each file
    logger.info(f"📋 Returning individual links for {len(individual_links)} files")
    return [(response, link) for link in individual_links]


def _get_json_from_repo(repo_id, json_file_name, repo_type="dataset"):
    """Download and load a JSON file from the repo.

    A missing repository or file returns an empty list. Any other failure
    (network, auth, outage, or invalid JSON) raises :class:`RepoReadError`
    so callers can tell "not found" from "storage unavailable". Exception
    messages are not logged, to avoid leaking tokens or paths.
    """
    json_path = None
    try:
        json_path = hf_hub_download(
            repo_id=repo_id,
            filename=json_file_name,
            repo_type=repo_type,
            token=get_token()
        )
        with open(json_path, 'r') as f:
            return json.load(f)
    except (RepositoryNotFoundError, EntryNotFoundError):
        logger.warning(f"JSON file {json_file_name} not found in {repo_id}.")
        return []
    except Exception as e:
        logger.error(
            "Error reading %s from %s: %s",
            json_file_name,
            repo_id,
            type(e).__name__,
        )
        raise RepoReadError(f"{type(e).__name__} reading {json_file_name}") from None
    finally:
        if json_path:
            try:
                os.remove(json_path)
            except OSError:
                pass

def _get_files_from_repo(repo_id, file_name, repo_type="dataset"):
    """Downloads and loads the file from the repo. File must be in upload_file_types. Returns empty list if not found or error."""
    filename = os.path.basename(file_name)
    ext = os.path.splitext(file_name)[1].lower()
    if ext not in get_settings().upload_file_types:
        logger.error(f"File {filename} with extension {ext} is not allowed for upload.")
        return None
    else:
        try:
            file_path = hf_hub_download(
                repo_id=repo_id,
                filename=file_name,
                repo_type=repo_type,
                token=get_token()
            )
            if not file_path:
                return None
            return file_path
        except RepositoryNotFoundError:
            logger.warning(f"Repository {repo_id} not found.")
            return None
        except EntryNotFoundError:
            logger.warning(f"file {file_name} not found in {repo_id}. Initializing with empty list.")
            return None
        except Exception as e:
            logger.error(f"Error fetching {file_name} from {repo_id}: {e}")
            return None

def _upload_json_to_repo(data, repo_id, json_file_name, repo_type="dataset"):
    """Uploads the JSON data to the specified file in the repo."""
    try:
        api = HfApi(token=get_token())
        # Use a temporary directory specified by TMPDIR or default to system temp
        temp_dir_for_json = tmp_dir()
        os.makedirs(temp_dir_for_json, exist_ok=True)

        with tempfile.NamedTemporaryFile(mode="w+", delete=False, suffix=".json", dir=temp_dir_for_json) as tmp_file:
            json.dump(data, tmp_file, indent=2)
            tmp_file_path = tmp_file.name

        logger.info(f"📤 Uploading JSON data to {json_file_name}...")
        api.upload_file(
            path_or_fileobj=tmp_file_path,
            path_in_repo=json_file_name,
            repo_id=repo_id,
            repo_type=repo_type,
            commit_message=f"Update {json_file_name}"
        )
        os.remove(tmp_file_path) # Clean up temporary file
        logger.info("✅ JSON data uploaded successfully")
        return True
    except Exception as e:
        logger.error(f"Failed to upload {json_file_name} to {repo_id}: {e}")
        if 'tmp_file_path' in locals() and os.path.exists(tmp_file_path):
            os.remove(tmp_file_path) # Ensure cleanup on error too
        return False


def _get_text_from_repo(repo_id, file_name, repo_type="dataset", token=None):
    """Download a small text file from the repo and return its contents.

    A missing file returns ``None``; any other failure raises
    :class:`RepoReadError`, the same split as :func:`_get_json_from_repo`
    (which returns ``[]`` for a missing repo or file). ``RepositoryNotFoundError``
    is treated as a read failure here (fail closed for ``users.csv``).
    The downloaded copy is removed after reading.
    """
    try:
        path = hf_hub_download(
            repo_id=repo_id,
            filename=file_name,
            repo_type=repo_type,
            token=token or get_token(),
        )
    except EntryNotFoundError:
        return None
    except Exception as e:  # RepositoryNotFoundError, network, auth...
        raise RepoReadError(f"{type(e).__name__} reading {file_name}") from None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _upload_text_to_repo(text, repo_id, file_name, repo_type="dataset", commit_message=None, token=None):
    """Upload ``text`` (UTF-8) to ``file_name`` in the repo. Returns True on success.

    Same pattern as :func:`_upload_json_to_repo` (temp file + ``HfApi.upload_file``),
    for non-JSON files such as ``wrdler/users.csv``. The contents are never logged.
    """
    tmp_file_path = None
    try:
        api = HfApi(token=token or get_token())
        temp_dir = tmp_dir()
        os.makedirs(temp_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=os.path.splitext(file_name)[1] or ".txt",
                                         dir=temp_dir, encoding="utf-8", newline="") as tmp_file:
            tmp_file.write(text)
            tmp_file_path = tmp_file.name
        logger.info(f"📤 Uploading {file_name}...")
        api.upload_file(
            path_or_fileobj=tmp_file_path,
            path_in_repo=file_name,
            repo_id=repo_id,
            repo_type=repo_type,
            commit_message=commit_message or f"Update {file_name}",
        )
        logger.info(f"✅ {file_name} uploaded successfully")
        return True
    except Exception as e:
        logger.error(f"Failed to upload {file_name} to {repo_id}: {type(e).__name__}")
        return False
    finally:
        if tmp_file_path and os.path.exists(tmp_file_path):
            os.remove(tmp_file_path)

def _list_repo_folders(repo_id: str, path_prefix: str, repo_type: str = "dataset") -> List[str]:
    """
    List folder names under a given path in a HuggingFace repository.

    Args:
        repo_id: The repository ID on Hugging Face
        path_prefix: The path prefix to list folders under (e.g., "leaderboards/daily/2025-01-27")
        repo_type: Repository type ("dataset", "model", "space"). Default is "dataset".

    Returns:
        List of folder names (not full paths) found under the path_prefix.
        A missing repository or path returns an empty list. Any other failure
        (network, auth, outage, throttling) raises :class:`RepoReadError`, the
        same split as :func:`_get_json_from_repo`, so a failed listing is never
        mistaken for "no boards yet" (which would make a submit create and
        overwrite ``...-0``). Exception messages are not logged, to avoid
        leaking tokens or paths.
    """
    try:
        api = HfApi(token=get_token())

        # List only the direct children of the prefix (one tree request per
        # page) instead of the whole recursive repo listing. The generator is
        # consumed here, inside the try, so request errors are mapped below.
        prefix = (path_prefix or "").strip("/")
        entries = list(api.list_repo_tree(
            repo_id=repo_id,
            path_in_repo=prefix or None,
            recursive=False,
            repo_type=repo_type,
            token=get_token(),
        ))
        folders = {
            entry.path.rstrip("/").rsplit("/", 1)[-1]
            for entry in entries
            if isinstance(entry, RepoFolder)
        }

        return sorted(folders)

    except (RepositoryNotFoundError, EntryNotFoundError):
        logger.warning(f"Repository {repo_id} not found.")
        return []
    except Exception as e:
        logger.error(
            "Error listing folders in %s/%s: %s",
            repo_id,
            path_prefix,
            type(e).__name__,
        )
        raise RepoReadError(f"{type(e).__name__} listing {path_prefix}") from None


def _list_repo_files_in_folder(repo_id: str, folder_path: str, repo_type: str = "dataset") -> List[str]:
    """
    List file names (not full paths) directly under a folder in a HuggingFace repository.

    Args:
        repo_id: The repository ID on Hugging Face
        folder_path: The folder path to list files under
        repo_type: Repository type. Default is "dataset".

    Returns:
        List of file names found directly in the folder.
        A missing repository or path returns an empty list. Any other failure
        raises :class:`RepoReadError`, like :func:`_list_repo_folders`. No
        caller in the app uses this function today.
    """
    try:
        api = HfApi(token=get_token())

        # Direct children only (non-recursive), as before: nested files were
        # excluded by the old "/" check. Consumed inside the try.
        prefix = (folder_path or "").strip("/")
        entries = list(api.list_repo_tree(
            repo_id=repo_id,
            path_in_repo=prefix or None,
            recursive=False,
            repo_type=repo_type,
            token=get_token(),
        ))
        files = [
            entry.path.rstrip("/").rsplit("/", 1)[-1]
            for entry in entries
            if isinstance(entry, RepoFile)
        ]

        return sorted(files)

    except (RepositoryNotFoundError, EntryNotFoundError):
        logger.warning(f"Repository {repo_id} not found.")
        return []
    except Exception as e:
        logger.error(
            "Error listing files in %s/%s: %s",
            repo_id,
            folder_path,
            type(e).__name__,
        )
        raise RepoReadError(f"{type(e).__name__} listing {folder_path}") from None
