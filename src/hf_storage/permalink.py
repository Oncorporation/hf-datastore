"""3D viewer permalinks.

Port of `generate_permalink` and `generate_permalink_from_urls` from Wrdler
`wrdler/modules/storage.py` 0.1.10. The viewer host stays a function argument
with the legacy default; when the caller leaves the default, the
`PERMALINK_VIEWER_URL` setting is used if it is set.
"""

from __future__ import annotations

import os
import urllib.parse

from .config import DEFAULT_PERMALINK_VIEWER_URL, get_settings


def generate_permalink(valid_files, base_url_external, permalink_viewer_url="surn-3d-viewer.hf.space"):
    """
    Given a list of valid files, checks if they contain exactly 1 model file and 2 image files.
    Constructs and returns a permalink URL with query parameters if the criteria is met.
    Otherwise, returns None.
    """
    model_link = None
    images_links = []
    audio_links = []
    video_links = []
    doc_links = []
    for f in valid_files:
        filename = os.path.basename(f)
        ext = os.path.splitext(filename)[1].lower()
        settings = get_settings()
        if ext in settings.model_extensions:
            if model_link is None:
                model_link = f"{base_url_external}/{filename}"
        elif ext in settings.image_extensions:
            images_links.append(f"{base_url_external}/{filename}")
        elif ext in settings.audio_extensions:
            audio_links.append(f"{base_url_external}/{filename}")
        elif ext in settings.video_extensions:
            video_links.append(f"{base_url_external}/{filename}")
        elif ext in settings.doc_extensions:
            doc_links.append(f"{base_url_external}/{filename}")
    if model_link and len(images_links) == 2:
        # Construct a permalink to the viewer project with query parameters.
        permalink_viewer_url = f"https://{_viewer_host(permalink_viewer_url)}/"
        params = {"3d": model_link, "hm": images_links[0], "image": images_links[1]}
        query_str = urllib.parse.urlencode(params)
        return f"{permalink_viewer_url}?{query_str}"
    return None

def generate_permalink_from_urls(model_url, hm_url, img_url, permalink_viewer_url="surn-3d-viewer.hf.space"):
    """
    Constructs and returns a permalink URL with query string parameters for the viewer.
    Each parameter is passed separately so that the image positions remain consistent.

    Parameters:
        model_url (str): Processed URL for the 3D model.
        hm_url (str): Processed URL for the height map image.
        img_url (str): Processed URL for the main image.
        permalink_viewer_url (str): The base viewer URL.

    Returns:
        str: The generated permalink URL.
    """
    import urllib.parse
    params = {"3d": model_url, "hm": hm_url, "image": img_url}
    query_str = urllib.parse.urlencode(params)
    return f"https://{_viewer_host(permalink_viewer_url)}/?{query_str}"


def _viewer_host(permalink_viewer_url: str) -> str:
    """Use the configured viewer URL when the caller kept the legacy default."""
    if permalink_viewer_url == DEFAULT_PERMALINK_VIEWER_URL:
        return get_settings().permalink_viewer_url or permalink_viewer_url
    return permalink_viewer_url
