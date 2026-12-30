from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from ... import database as db

router = APIRouter(prefix="/api/thumbnails", tags=["thumbnails"])

# Thumbnail paths are immutable — once a segment is created its thumbnail_path never
# changes, so we cache segment_id → path forever (process lifetime).
# A missing/deleted file still returns 404 via the is_file() check.
_thumbnail_path_cache: dict[int, str] = {}
_THUMB_CACHE_MAX = 50_000


def prime_thumbnail_cache(segment_id: int, thumb_path: str | None) -> None:
    """Populate the in-memory thumbnail path cache when segment lists are returned, avoiding per-image DB hits."""
    if not thumb_path:
        return
    if len(_thumbnail_path_cache) >= _THUMB_CACHE_MAX:
        _thumbnail_path_cache.clear()
    _thumbnail_path_cache[segment_id] = thumb_path

# Thumbnails are immutable: cache them in the browser for 1 year.
_THUMB_CACHE_HEADER = "public, max-age=31536000, immutable"


@router.get("/{segment_id}")
async def get_thumbnail(segment_id: int):
    thumb_path = _thumbnail_path_cache.get(segment_id, "")
    if thumb_path and not Path(thumb_path).is_file():
        _thumbnail_path_cache.pop(segment_id, None)
        thumb_path = ""
    if not thumb_path:
        seg = await db.get_segment_by_id(segment_id)
        if not seg:
            raise HTTPException(status_code=404, detail="Segment not found")
        thumb_path = seg.get("thumbnail_path") or ""
        if thumb_path:
            _thumbnail_path_cache[segment_id] = thumb_path

    if not thumb_path or not Path(thumb_path).is_file():
        raise HTTPException(status_code=404, detail="Thumbnail not available")

    return FileResponse(
        thumb_path,
        media_type="image/jpeg",
        headers={"Cache-Control": _THUMB_CACHE_HEADER},
    )
