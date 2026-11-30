from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from sqlalchemy import desc, or_
from typing import Optional
from pydantic import BaseModel, model_validator
from datetime import datetime, timezone
from database import get_db
import models
from auth_utils import get_current_admin, get_current_user

router = APIRouter()

# Published, or legacy rows where the flag is NULL (NULL != False is NULL in SQL).
PUBLISHED = or_(models.Lecture.is_published == True, models.Lecture.is_published == None)


class LectureCreate(BaseModel):
    title_en: str
    title_ha: Optional[str] = None
    description_en: Optional[str] = None
    description_ha: Optional[str] = None
    category_id: Optional[int] = None
    thumbnail: Optional[str] = None
    duration: Optional[int] = None
    tags: Optional[str] = None
    is_featured: bool = False
    is_trending: bool = False
    is_published: bool = True


import re as _re

_YT_ID = _re.compile(r"(?:v=|youtu\.be/|/embed/|/shorts/)([A-Za-z0-9_-]{11})")

def youtube_thumbnail(url):
    """YouTube's own thumbnail image for a video URL, or None."""
    m = _YT_ID.search(url or "")
    return f"https://img.youtube.com/vi/{m.group(1)}/hqdefault.jpg" if m else None

def thumbnail_for(lec):
    """Image to show for a lecture.
    - A YouTube link pasted into the thumbnail field is converted to YouTube's image
      (a YouTube page link is not an image and shows as blank).
    - Otherwise an uploaded/image URL is used as-is.
    - Otherwise the first YouTube video's thumbnail."""
    yt_from_thumb = youtube_thumbnail(lec.thumbnail)
    if yt_from_thumb:
        return yt_from_thumb
    if lec.thumbnail:
        return lec.thumbnail
    for v in (lec.videos or []):
        t = youtube_thumbnail(v.youtube_url)
        if t:
            return t
    return None


def lecture_to_dict(lec):
    return {
        "id": lec.id,
        "title_en": lec.title_en,
        "title_ha": lec.title_ha,
        "description_en": lec.description_en,
        "description_ha": lec.description_ha,
        "thumbnail": thumbnail_for(lec),
        "duration": lec.duration,
        "view_count": lec.view_count or 0,
        "like_count": lec.like_count or 0,
        "is_featured": lec.is_featured,
        "is_trending": lec.is_trending,
        "is_published": lec.is_published,
        "tags": lec.tags,
        "category": {
            "id": lec.category.id,
            "name_en": lec.category.name_en,
            "name_ha": lec.category.name_ha,
            "slug": lec.category.slug,
        } if lec.category else None,
        "date_recorded": lec.date_recorded.isoformat() if lec.date_recorded else None,
        "created_at": lec.created_at.isoformat() if lec.created_at else None,
        "video_count": len(lec.videos) if lec.videos else 0,
        "audio_count": len(lec.audio_files) if lec.audio_files else 0,
    }


@router.get("/")
def get_lectures(
    skip: int = 0,
    limit: int = Query(100, le=500),  # raised so the admin picker (and older cached app versions asking for 200) work
    category_id: Optional[int] = None,
    is_featured: Optional[bool] = None,
    is_trending: Optional[bool] = None,
    db: Session = Depends(get_db),
):
    q = db.query(models.Lecture).filter(PUBLISHED)
    if category_id:
        q = q.filter(models.Lecture.category_id == category_id)
    if is_featured is not None:
        q = q.filter(models.Lecture.is_featured == is_featured)
    if is_trending is not None:
        q = q.filter(models.Lecture.is_trending == is_trending)
    total = q.count()
    lectures = q.order_by(desc(models.Lecture.created_at)).offset(skip).limit(limit).all()
    return {"total": total, "lectures": [lecture_to_dict(l) for l in lectures]}


@router.get("/featured")
def get_featured(db: Session = Depends(get_db)):
    lectures = (
        db.query(models.Lecture)
        .filter(models.Lecture.is_featured == True, PUBLISHED)
        .order_by(desc(models.Lecture.created_at))
        .limit(10)
        .all()
    )
    return [lecture_to_dict(l) for l in lectures]


@router.get("/trending")
def get_trending(db: Session = Depends(get_db)):
    lectures = (
        db.query(models.Lecture)
        .filter(models.Lecture.is_trending == True, PUBLISHED)
        .order_by(desc(models.Lecture.view_count))
        .limit(10)
        .all()
    )
    return [lecture_to_dict(l) for l in lectures]


@router.get("/latest")
def get_latest(db: Session = Depends(get_db)):
    lectures = (
        db.query(models.Lecture)
        .filter(PUBLISHED)
        .order_by(desc(models.Lecture.created_at))
        .limit(20)
        .all()
    )
    return [lecture_to_dict(l) for l in lectures]


@router.get("/most-viewed")
def get_most_viewed(db: Session = Depends(get_db)):
    lectures = (
        db.query(models.Lecture)
        .filter(PUBLISHED)
        .order_by(desc(models.Lecture.view_count))
        .limit(10)
        .all()
    )
    return [lecture_to_dict(l) for l in lectures]


@router.get("/{lecture_id}")
def get_lecture(lecture_id: int, db: Session = Depends(get_db)):
    lec = db.query(models.Lecture).filter(models.Lecture.id == lecture_id).first()
    if not lec or lec.is_published is False:
        raise HTTPException(status_code=404, detail="Lecture not found")
    lec.view_count = (lec.view_count or 0) + 1
    db.commit()
    data = lecture_to_dict(lec)
    data["videos"] = [
        {
            "id": v.id,
            "title": v.title,
            "stream_url": v.stream_url,
            "youtube_url": v.youtube_url,
            "quality": v.quality,
            "duration": v.duration,
        }
        for v in lec.videos
    ]
    data["audio_files"] = [
        {
            "id": a.id,
            "title": a.title,
            "stream_url": a.stream_url,
            "duration": a.duration,
            "bitrate": a.bitrate,
        }
        for a in lec.audio_files
    ]
    return data


@router.post("/")
def create_lecture(
    data: LectureCreate,
    db: Session = Depends(get_db),
    admin=Depends(get_current_admin),
):
    if not data.title_en.strip():
        raise HTTPException(status_code=400, detail="Title is required")
    if data.category_id is not None:
        if not db.query(models.Category).filter(models.Category.id == data.category_id).first():
            raise HTTPException(status_code=400, detail=f"Category {data.category_id} does not exist")
    lec = models.Lecture(
        title_en=data.title_en,
        title_ha=data.title_ha or data.title_en,
        description_en=data.description_en,
        description_ha=data.description_ha,
        category_id=data.category_id,
        thumbnail=data.thumbnail,
        duration=data.duration,
        tags=data.tags,
        is_featured=data.is_featured,
        is_trending=data.is_trending,
        is_published=True,
        view_count=0,
        like_count=0,
    )
    db.add(lec)
    db.commit()
    db.refresh(lec)
    return lecture_to_dict(lec)


@router.put("/{lecture_id}")
def update_lecture(
    lecture_id: int,
    data: LectureCreate,
    db: Session = Depends(get_db),
    admin=Depends(get_current_admin),
):
    lec = db.query(models.Lecture).filter(models.Lecture.id == lecture_id).first()
    if not lec:
        raise HTTPException(status_code=404, detail="Not found")
    if data.category_id is not None:
        if not db.query(models.Category).filter(models.Category.id == data.category_id).first():
            raise HTTPException(status_code=400, detail=f"Category {data.category_id} does not exist")
    for key, val in data.model_dump(exclude_unset=True).items():
        setattr(lec, key, val)
    db.commit()
    db.refresh(lec)
    return lecture_to_dict(lec)


@router.delete("/{lecture_id}")
def delete_lecture(
    lecture_id: int,
    db: Session = Depends(get_db),
    admin=Depends(get_current_admin),
):
    lec = db.query(models.Lecture).filter(models.Lecture.id == lecture_id).first()
    if not lec:
        raise HTTPException(status_code=404, detail="Not found")
    db.query(models.Video).filter(models.Video.lecture_id == lecture_id).delete()
    db.query(models.AudioFile).filter(models.AudioFile.lecture_id == lecture_id).delete()
    db.query(models.Favorite).filter(models.Favorite.lecture_id == lecture_id).delete()
    db.query(models.WatchHistory).filter(models.WatchHistory.lecture_id == lecture_id).delete()
    db.delete(lec)
    db.commit()
    return {"message": "Deleted"}


class WatchProgress(BaseModel):
    progress: float = 0

    @model_validator(mode="after")
    def clamp(self):
        self.progress = max(0.0, min(100.0, self.progress))
        return self


@router.post("/{lecture_id}/watch")
def record_watch(
    lecture_id: int,
    data: WatchProgress,
    db: Session = Depends(get_db),
    user=Depends(get_current_user),
):
    """Upsert the current user's watch progress for a lecture (used to power Watch History)."""
    if not db.query(models.Lecture).filter(models.Lecture.id == lecture_id).first():
        raise HTTPException(status_code=404, detail="Lecture not found")
    entry = db.query(models.WatchHistory).filter(
        models.WatchHistory.user_id == user.id,
        models.WatchHistory.lecture_id == lecture_id,
    ).first()
    if entry:
        entry.progress = data.progress
        entry.last_watched = datetime.now(timezone.utc)
    else:
        entry = models.WatchHistory(user_id=user.id, lecture_id=lecture_id, progress=data.progress)
        db.add(entry)
    db.commit()
    return {"message": "Progress saved"}
