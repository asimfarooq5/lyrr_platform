"""
Book endpoints
"""

from fastapi import APIRouter, Depends, HTTPException, status, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, and_, or_, func
from typing import List, Optional, Dict, Any
import json

from app.core.database import get_db
from app.core.config import settings
from app.api.v1.endpoints.auth import get_current_active_user
from app.core.security import generate_drm_key, create_media_token
from app.models.user import User
from app.models.book import Book, Chapter, BookMedia, UserBook, BookStatus, Language
from app.schemas.book import (
    BookResponse, BookDetailResponse, BookListResponse,
    BookSearchRequest, LicenseResponse, BookContentResponse, BookSyncResponse,
    AdminBookUpdate
)

router = APIRouter()


@router.get("", response_model=BookListResponse)
async def list_books(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    language: Optional[Language] = None,
    search: Optional[str] = None,
    featured_only: bool = False,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """List published books"""
    query = select(Book).where(Book.status == BookStatus.PUBLISHED)
    
    if language:
        query = query.where(Book.language == language)
    
    if featured_only:
        query = query.where(Book.is_featured == True)
    
    if search:
        # Escape LIKE wildcards so user input is matched literally
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        search_filter = or_(
            Book.title.ilike(f"%{escaped}%", escape="\\"),
            Book.author.ilike(f"%{escaped}%", escape="\\"),
            Book.description.ilike(f"%{escaped}%", escape="\\")
        )
        query = query.where(search_filter)
    
    # Count total
    count_query = select(func.count()).select_from(query.subquery())
    total_result = await db.execute(count_query)
    total = total_result.scalar()
    
    # Paginate
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    books = result.scalars().all()
    
    # Mark which of these the reader already owns, so the store shows "In Your
    # Library" instead of inviting them to add it again.
    owned = set((await db.execute(
        select(UserBook.book_id).where(UserBook.user_id == current_user.id)
    )).scalars().all())
    for book in books:
        book.is_purchased = book.id in owned

    return {
        "items": books,
        "total": total,
        "page": page,
        "page_size": page_size
    }


@router.get("/authors")
async def list_authors(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """List distinct authors with their published book counts (FRS §5).

    Declared BEFORE the ``/{book_id}`` route on purpose — FastAPI matches in
    registration order, so a later declaration would have "authors" swallowed
    as a book id.
    """
    result = await db.execute(
        select(Book.author, func.count(Book.id).label("book_count"))
        .where(
            Book.status == BookStatus.PUBLISHED,
            Book.author.isnot(None),
            Book.author != "",
        )
        .group_by(Book.author)
        .order_by(Book.author.asc())
    )
    return {
        "items": [
            {"name": row.author, "book_count": row.book_count}
            for row in result.all()
        ]
    }


@router.get("/{book_id}")
async def get_book(
    book_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Get book details with chapters"""
    from sqlalchemy.orm import selectinload
    result = await db.execute(
        select(Book)
        .options(selectinload(Book.chapters), selectinload(Book.media))
        .where(and_(Book.id == book_id, Book.status == BookStatus.PUBLISHED))
    )
    book = result.scalar_one_or_none()
    
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    # Narration is per chapter for a multi-file audiobook; expose it alongside
    # the text so the reader can play the clip that belongs to the open chapter.
    # The URL carries a short-lived book-scoped token: players cannot send an
    # Authorization header, and this keeps working when media auth is enforced.
    media_token = create_media_token(book_id, current_user.id, current_user.hashed_password)
    chapter_audio = {
        m.chapter_id: (
            f"{m.audio_url}{'&' if '?' in m.audio_url else '?'}token={media_token}"
        )
        for m in book.media
        if m.chapter_id and m.audio_url
    }

    return JSONResponse(content=jsonable_encoder({
        "id": book.id,
        "title": book.title,
        "author": book.author,
        "description": book.description,
        "cover_url": book.cover_url,
        "language": book.language.value if hasattr(book.language, 'value') else book.language,
        "duration": book.duration,
        "word_count": book.word_count,
        "status": book.status.value if hasattr(book.status, 'value') else book.status,
        "is_featured": book.is_featured,
        "is_purchased": await db.scalar(
            select(func.count()).select_from(UserBook).where(and_(
                UserBook.user_id == current_user.id, UserBook.book_id == book_id
            ))
        ) > 0,
        "created_at": str(book.created_at) if book.created_at else None,
        "chapters": [
            {
                "id": ch.id,
                # Chapter text is deliberately NOT included here. This endpoint
                # is the book's detail/cover sheet; the reader gets the words
                # from /content. Returning the full text in both meant opening a
                # book pulled the whole manuscript twice.
                "title": ch.title,
                "order_index": ch.order_index,
                "audio_url": chapter_audio.get(ch.id),
            }
            for ch in book.chapters
        ],
        "media": [
            {
                "id": m.id,
                "chapter_id": m.chapter_id,
                "format": m.format,
                "quality": m.quality,
                "duration": m.duration,
                "is_ai_narrated": m.is_ai_narrated,
                "voice_id": m.voice_id,
            }
            for m in book.media
        ],
    }))


async def _has_book_access(db: AsyncSession, current_user: User, book_id: str) -> bool:
    if settings.BYPASS_LIBRARY_PERMISSIONS or current_user.is_admin:
        return True
    result = await db.execute(
        select(UserBook).where(
            and_(UserBook.user_id == current_user.id, UserBook.book_id == book_id)
        )
    )
    return result.scalar_one_or_none() is not None


@router.get("/{book_id}/content", response_model=BookContentResponse)
async def get_book_content(
    book_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Get book text content (chapters and words).

    Free Access / Book preview (FRS §11): a book that hasn't been purchased
    or subscribed to returns only its first chapter, flagged as a preview,
    instead of a hard 403 - matching a bookstore "read a sample" flow.
    """
    has_access = await _has_book_access(db, current_user, book_id)

    result = await db.execute(
        select(Chapter).where(Chapter.book_id == book_id).order_by(Chapter.order_index)
    )
    chapters = result.scalars().all()

    is_preview = False
    if not has_access:
        book_result = await db.execute(select(Book).where(Book.id == book_id))
        book = book_result.scalar_one_or_none()
        if book and book.price:  # paid books gate everything but the sample
            chapters = chapters[:1]
            is_preview = True
        # Free books (price is None/0) remain fully readable without a license.

    return jsonable_encoder({
        "chapters": [
            {
                "id": ch.id,
                "book_id": ch.book_id,
                "title": ch.title,
                "order_index": ch.order_index,
                "content": ch.content or [],
                "sync_data": ch.sync_data,
            }
            for ch in chapters
        ],
        "is_preview": is_preview,
    })


@router.get("/{book_id}/sync", response_model=BookSyncResponse)
async def get_book_sync(
    book_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Get book synchronization data (word timings).

    Mirrors the preview gating in /content (FRS §11): unpurchased paid books
    only get sync data for the free sample chapter.
    """
    has_access = await _has_book_access(db, current_user, book_id)

    result = await db.execute(
        select(Chapter).where(Chapter.book_id == book_id).order_by(Chapter.order_index)
    )
    chapters = result.scalars().all()

    if not has_access:
        book_result = await db.execute(select(Book).where(Book.id == book_id))
        book = book_result.scalar_one_or_none()
        if book and book.price:
            chapters = chapters[:1]

    # Flatten sync data from all chapters
    all_sync = []
    for chapter in chapters:
        if chapter.sync_data:
            all_sync.extend(chapter.sync_data)

    return jsonable_encoder({"sync_data": all_sync})


@router.post("/{book_id}/license")
async def get_license(
    book_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Get DRM license for book"""
    # Body is optional and only carries an optional device_id.
    body = await request.body()
    device_id = None
    if body:
        try:
            data = json.loads(body)
            if isinstance(data, dict):
                device_id = data.get("device_id")
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid JSON body")
    
    # Verify user has book (bypassable for MVP/demo)
    user_book = None
    if not settings.BYPASS_LIBRARY_PERMISSIONS:
        result = await db.execute(
            select(UserBook).where(
                and_(UserBook.user_id == current_user.id, UserBook.book_id == book_id)
            )
        )
        user_book = result.scalar_one_or_none()
        
        if not user_book:
            raise HTTPException(status_code=403, detail="Book not purchased")
        
        from datetime import datetime, timezone
        if user_book.expires_at and user_book.expires_at < datetime.now(timezone.utc):
            raise HTTPException(status_code=403, detail="License expired")
    
    license_key = generate_drm_key(book_id, current_user.id, device_id or "unknown")
    
    # Get media URL for the first audio file
    media_result = await db.execute(
        select(BookMedia).where(BookMedia.book_id == book_id).limit(1)
    )
    media = media_result.scalar_one_or_none()
    
    audio_url = media.audio_url if media else None
    # If relative URL, make it absolute
    if audio_url and audio_url.startswith("/"):
        base_url = str(request.base_url).rstrip("/")
        audio_url = f"{base_url}{audio_url}"

    # The player and the offline downloader cannot send an Authorization
    # header, so the audio URL carries its own short-lived, book-scoped token.
    # Minted fresh here (rather than reusing the access token) so a URL that
    # leaks into a log expires quickly and can only ever fetch this one book.
    if audio_url:
        media_token = create_media_token(book_id, current_user.id, current_user.hashed_password)
        separator = "&" if "?" in audio_url else "?"
        audio_url = f"{audio_url}{separator}token={media_token}"
    
    return {
        "license_key": license_key,
        "expires_at": user_book.expires_at if user_book else None,
        "download_url": audio_url,
        "encryption_key_id": media.encryption_key_id if media else None
    }


@router.post("/{book_id}/purchase")
async def purchase_book(
    book_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Purchase a book (records a completed payment and grants a license).

    Equivalent to a card checkout that settles immediately; keeps backward
    compatibility with the mobile app purchase button.
    """
    # Check if already purchased
    result = await db.execute(
        select(UserBook).where(
            and_(UserBook.user_id == current_user.id, UserBook.book_id == book_id)
        )
    )
    # Already owned: treat as success. The mobile button reads as "Add to
    # Library" even for a book that is already there, so failing here would
    # leave the reader tapping a button that appears to do nothing.
    existing = result.scalar_one_or_none()
    if existing:
        return JSONResponse(content=jsonable_encoder({
            "message": "Book is already in your library",
            "book_id": book_id,
            "already_owned": True,
        }))

    # Get book
    book_result = await db.execute(select(Book).where(Book.id == book_id))
    book = book_result.scalar_one_or_none()

    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    from app.services import payments as payment_service

    payment = await payment_service.create_checkout(
        db,
        user_id=current_user.id,
        method=payment_service.METHOD_CARD,
        item_type="book",
        book_id=book_id,
    )
    payment.status = payment_service.STATUS_COMPLETED
    payment.completed_at = payment_service._utcnow()
    await payment_service._grant_book_access(db, current_user.id, book_id)
    await db.commit()
    await db.refresh(payment)

    return {
        "message": "Book purchased successfully",
        "book_id": book_id,
        "payment_id": payment.id,
        "reference": payment.reference,
    }


@router.post("/{book_id}/download")
async def download_book(
    book_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Mark book as downloaded for offline access"""
    result = await db.execute(
        select(UserBook).where(
            and_(UserBook.user_id == current_user.id, UserBook.book_id == book_id)
        )
    )
    user_book = result.scalar_one_or_none()
    
    if not user_book:
        raise HTTPException(status_code=403, detail="Book not purchased")
    
    from datetime import datetime, timezone
    
    user_book.is_downloaded = True
    user_book.downloaded_at = datetime.now(timezone.utc)
    await db.commit()
    
    return {"message": "Download recorded", "book_id": book_id}


@router.put("/{book_id}")
async def update_book(
    book_id: str,
    book_data: AdminBookUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Update a book (admin use).

    Only the fields declared on ``AdminBookUpdate`` can be changed — the request
    is validated against an explicit allow-list so a client can never overwrite
    arbitrary model columns (mass assignment).
    """
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required")

    result = await db.execute(select(Book).where(Book.id == book_id))
    book = result.scalar_one_or_none()
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")

    # exclude_unset: only apply fields the client actually sent.
    for key, value in book_data.model_dump(exclude_unset=True).items():
        setattr(book, key, value)

    await db.commit()
    await db.refresh(book)
    return {"message": "Book updated", "book_id": book_id}


@router.delete("/{book_id}")
async def delete_book(
    book_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
):
    """Delete a book (admin use)"""
    if not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Admin privileges required")
    
    result = await db.execute(select(Book).where(Book.id == book_id))
    book = result.scalar_one_or_none()
    if not book:
        raise HTTPException(status_code=404, detail="Book not found")
    
    await db.delete(book)
    await db.commit()
    return {"message": "Book deleted"}
