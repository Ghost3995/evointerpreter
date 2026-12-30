"""檢查 GitHub Releases 是否有新版本（只讀公開的 release 資訊，不傳送任何使用者資料）。

查不到下載頁面（GitHub 回 404）時：自動檢查靜默略過；手動檢查請使用者晚點再試或自己打開下載頁面。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional, Tuple

import httpx

from .config import APP_VERSION, PROJECT_REPO

CHECK_INTERVAL_S = 24 * 3600
# v3.24.1：手動「立即檢查更新」查不到時要講人話、說清楚怎麼拿新版；自動檢查不出聲（不要每天跳一次）。
NOT_FOUND_MSG = f"現在查不到下載頁面。請晚點再試，或直接打開 github.com/{PROJECT_REPO}/releases"

BAD_SIGNATURE_MSG = "新版的說明檔沒有通過安全檢查，這次不更新。請稍後再試，或到 GitHub 的下載頁面看看。"


@dataclass
class UpdateInfo:
    version: str  # 例如 "3.5.0"
    url: str  # release 頁面
    name: str = ""
    notes: str = ""
    manifest: object = None  # v3.75：簽章過的新版說明（signed_update.Manifest）；有＝可以一鍵更新


class UpdateCheckError(RuntimeError):
    pass


def parse_version(text: str) -> Tuple[int, ...]:
    """'v3.4.0' / '3.4' / 'v3.4.0-beta' → (3, 4, 0)；無法解析回傳空 tuple。"""
    m = re.search(r"(\d+(?:\.\d+)*)", text or "")
    if not m:
        return ()
    parts = [int(x) for x in m.group(1).split(".")]
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(remote: str, local: str = APP_VERSION) -> bool:
    r, l_ = parse_version(remote), parse_version(local)
    return bool(r) and bool(l_) and r > l_


def fetch_latest(repo: str = PROJECT_REPO, timeout: float = 6.0, client: Optional[httpx.Client] = None) -> UpdateInfo:
    if not repo:
        raise UpdateCheckError("尚未設定 GitHub repo")
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": f"EvoInterpreter/{APP_VERSION}"}
    own = client is None
    c = client or httpx.Client(timeout=httpx.Timeout(timeout, connect=4.0))
    try:
        resp = c.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise UpdateCheckError(f"無法連線到 GitHub（{exc.__class__.__name__}）") from exc
    finally:
        if own:
            c.close()
    if resp.status_code == 404:
        raise UpdateCheckError(NOT_FOUND_MSG)
    if resp.status_code == 403:
        raise UpdateCheckError("GitHub 暫時限制查詢次數，請稍後再試")
    if resp.status_code >= 400:
        raise UpdateCheckError(f"GitHub 回應錯誤（{resp.status_code}）")
    data = resp.json()
    tag = str(data.get("tag_name") or data.get("name") or "")
    ver = ".".join(str(x) for x in parse_version(tag))
    if not ver:
        raise UpdateCheckError("無法解析最新版本號")
    return UpdateInfo(
        version=ver,
        url=str(data.get("html_url") or f"https://github.com/{repo}/releases/latest"),
        name=str(data.get("name") or tag),
        notes=str(data.get("body") or "")[:2000],
    )


def check_for_update(repo: str = PROJECT_REPO) -> Optional[UpdateInfo]:
    """有新版回傳 UpdateInfo，已是最新回傳 None；失敗拋 UpdateCheckError。

    v3.75：能一鍵更新的安裝版先查簽章過的新版（新 repo）；那邊還沒公開才查舊的下載頁面。"""
    from . import self_update, signed_update

    if self_update.can_install():
        try:
            m = self_update.check()
            return UpdateInfo(version=m.version, url=self_update.PAGE_URL, manifest=m) if m else None
        except self_update.NotPublished:
            pass
        except httpx.HTTPError as exc:
            raise UpdateCheckError(f"無法連線到 GitHub（{exc.__class__.__name__}）") from exc
        except signed_update.UpdateRejected as exc:
            raise UpdateCheckError(BAD_SIGNATURE_MSG) from exc
    info = fetch_latest(repo)
    return info if is_newer(info.version) else None
