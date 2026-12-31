"""URL shortener backed by a JSON file in storage.

Port of `gen_full_url`, `_generate_short_id`, `_find_url_in_json` and
`_add_url_to_json` from Wrdler `wrdler/modules/storage.py` 0.1.10.

The JSON helpers are looked up on :mod:`hf_datastore.backend` at call time, so
shortener reads and writes follow the selected backend (dataset, write queue or
bucket). `upload_files_to_repo` in :mod:`hf_datastore.dataset` uses
`gen_full_url_dataset` instead, which stays on the dataset.
"""

from __future__ import annotations

import base64
import contextvars
import os


def _generate_short_id(length=8):
    """Generates a random base64 URL-safe string."""
    return base64.urlsafe_b64encode(os.urandom(length * 2))[:length].decode('utf-8')

def _find_url_in_json(data, short_url=None, full_url=None):
    """
    Searches the JSON data.
    If short_url is provided, returns the corresponding full_url or None.
    If full_url is provided, returns the corresponding short_url or None.
    """
    if not data: # Handles cases where data might be None or empty
        return None
    if short_url:
        for item in data:
            if item.get("short_url") == short_url:
                return item.get("full_url")
    if full_url:
        for item in data:
            if item.get("full_url") == full_url:
                return item.get("short_url")
    return None

def _add_url_to_json(data, short_url, full_url):
    """Adds a new short_url/full_url pair to the data. Returns updated data."""
    if data is None:
        data = []
    data.append({"short_url": short_url, "full_url": full_url})
    return data

def gen_full_url(short_url=None, full_url=None, repo_id=None, repo_type="dataset", permalink_viewer_url="surn-3d-viewer.hf.space", json_file="shortener.json"):
    """
    Manages short URLs and their corresponding full URLs in a JSON file stored in a Hugging Face repository.

    - If short_url is provided, attempts to retrieve and return the full_url.
    - If full_url is provided, attempts to retrieve an existing short_url or creates a new one, stores it, and returns the short_url.
    - If both are provided, checks for consistency or creates a new entry.
    - If neither is provided, or repo_id is missing, returns an error status.

    Returns:
        tuple: (status_message, result_url)
               status_message can be "success", "created", "exists", "error", "not_found".
               result_url is the relevant URL (short or full) or None if an error occurs or not found.
    """
    if not repo_id:
        return "error_repo_id_missing", None
    if not short_url and not full_url:
        return "error_no_input", None

    url_data = _json_reader()(repo_id, json_file, repo_type)

    # Case 1: Only short_url provided (lookup full_url)
    if short_url and not full_url:
        found_full_url = _find_url_in_json(url_data, short_url=short_url)
        return ("success_retrieved_full", found_full_url) if found_full_url else ("not_found_short", None)

    # Case 2: Only full_url provided (lookup or create short_url)
    if full_url and not short_url:
        existing_short_url = _find_url_in_json(url_data, full_url=full_url)
        if existing_short_url:
            return "success_retrieved_short", existing_short_url
        else:
            # Create new short_url
            new_short_id = _generate_short_id()
            url_data = _add_url_to_json(url_data, new_short_id, full_url)
            if _json_writer()(url_data, repo_id, json_file, repo_type):
                return "created_short", new_short_id
            else:
                return "error_upload", None

    # Case 3: Both short_url and full_url provided
    if short_url and full_url:
        found_full_for_short = _find_url_in_json(url_data, short_url=short_url)
        found_short_for_full = _find_url_in_json(url_data, full_url=full_url)

        if found_full_for_short == full_url:
            return "exists_match", short_url
        if found_full_for_short is not None and found_full_for_short != full_url:
            return "error_conflict_short_exists_different_full", short_url
        if found_short_for_full is not None and found_short_for_full != short_url:
            return "error_conflict_full_exists_different_short", found_short_for_full

        # If short_url is provided and not found, or full_url is provided and not found,
        # or neither is found, then create a new entry with the provided short_url and full_url.
        # This effectively allows specifying a custom short_url if it's not already taken.
        url_data = _add_url_to_json(url_data, short_url, full_url)
        if _json_writer()(url_data, repo_id, json_file, repo_type):
            return "created_specific_pair", short_url
        else:
            return "error_upload", None

    return "error_unhandled_case", None # Should not be reached


_use_dataset: contextvars.ContextVar[bool] = contextvars.ContextVar("hf_datastore_shortener_dataset", default=False)


def _json_reader():
    if _use_dataset.get():
        from . import dataset

        return dataset._get_json_from_repo
    from . import backend

    return backend._get_json_from_repo


def _json_writer():
    if _use_dataset.get():
        from . import dataset

        return dataset._upload_json_to_repo
    from . import backend

    return backend._upload_json_to_repo



def gen_full_url_dataset(short_url=None, full_url=None, repo_id=None, repo_type="dataset", permalink_viewer_url="surn-3d-viewer.hf.space", json_file="shortener.json"):
    """`gen_full_url` that always reads and writes the dataset (used by `dataset.upload_files_to_repo`)."""
    token = _use_dataset.set(True)
    try:
        return gen_full_url(short_url, full_url, repo_id, repo_type, permalink_viewer_url, json_file)
    finally:
        _use_dataset.reset(token)
