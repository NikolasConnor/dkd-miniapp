"""ДКД Mini App — HTTP API (FastAPI).

Здесь только маршруты и проверка входных данных. Вся логика — в core.py.
Права проверяются на сервере через зависимости admin_user / president_user:
каждый маршрут /api/admin/* и /api/president/* обязан их использовать
(это проверяет tests/test_static.py).
"""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, File, Form, Header, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

import core
from core import DKDError

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))

APP_DIR = os.path.dirname(os.path.abspath(__file__))


@asynccontextmanager
async def lifespan(_: FastAPI):
    import asyncio
    core.init_client_from_env()
    stop = asyncio.Event()

    async def scheduled_news_worker():
        while not stop.is_set():
            try:
                await asyncio.to_thread(core.process_due_scheduled_news)
            except Exception:
                logging.exception("Scheduled news worker iteration failed")
            try:
                await asyncio.wait_for(stop.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass

    worker = asyncio.create_task(scheduled_news_worker(), name="scheduled-news-worker")
    try:
        yield
    finally:
        stop.set()
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass


app = FastAPI(title="DKD Mini App API", version=core.APP_VERSION, lifespan=lifespan)

# Фронтенд отдаётся этим же сервером (same-origin), CORS не нужен.
# Если интерфейс размещён на другом домене — перечислите его в CORS_ORIGINS через запятую.
_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if _origins:
    app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_methods=["*"],
                       allow_headers=["Content-Type", "X-Telegram-Init-Data", "Authorization"])


@app.exception_handler(DKDError)
async def dkd_error_handler(_: Request, exc: DKDError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.detail})


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


# ----------------------------------------------------------------------------
# Авторизация (зависимости)
# ----------------------------------------------------------------------------


def auth_user(
    request: Request,
    x_telegram_init_data: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> dict:
    # Native Android session is checked server-side; Telegram Mini App auth remains unchanged.
    bearer = ""
    if authorization and authorization.lower().startswith("bearer "):
        bearer = authorization[7:].strip()
    session = bearer or request.cookies.get("dkd_session", "")
    if session:
        return core.verify_android_session(session)
    if x_telegram_init_data and x_telegram_init_data != "native-session":
        return core.verify_init_data(x_telegram_init_data)
    return core.verify_init_data("")


def admin_user(user: dict = Depends(auth_user)) -> dict:
    core.require_admin(user)
    return user


def president_user(user: dict = Depends(auth_user)) -> dict:
    core.require_president(user)
    return user


# ----------------------------------------------------------------------------
# Авторизация самостоятельного Android-приложения
# ----------------------------------------------------------------------------


class AndroidCodeCreate(BaseModel):
    telegram_id: int = Field(gt=0)


class AndroidCodeRedeem(BaseModel):
    code: str = Field(min_length=8, max_length=64)


@app.post("/api/android/auth/redeem")
def android_redeem_code(payload: AndroidCodeRedeem):
    return core.redeem_android_login_code(payload.code)


@app.post("/api/admin/android/login-code")
def admin_create_android_login_code(payload: AndroidCodeCreate, user: dict = Depends(admin_user)):
    return core.create_android_login_code(user["id"], payload.telegram_id)


@app.post("/api/android/auth/logout")
def android_logout(request: Request, user: dict = Depends(auth_user),
                   authorization: str | None = Header(default=None)):
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    token = token or request.cookies.get("dkd_session", "")
    return core.revoke_android_session(token)


# ----------------------------------------------------------------------------
# Страница и служебное
# ----------------------------------------------------------------------------


@app.get("/")
def home():
    path = os.path.join(APP_DIR, "index.html")
    if not os.path.isfile(path):
        raise DKDError(500, "Не найден index.html рядом с app.py.")
    return FileResponse(path, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health():
    # Не сообщаем о здоровье, если обязательные настройки отсутствуют.
    status = core.configured()
    ok = bool(status.get("supabase_configured") and status.get("telegram_configured"))
    return JSONResponse(status_code=200 if ok else 503, content={"ok": ok, **status})


@app.get("/api/config")
def config():
    # Public Android release metadata. Clients compare version_code on launch/resume.
    try:
        version_code = max(1, int(os.getenv("ANDROID_VERSION_CODE", "7")))
    except ValueError:
        version_code = 8
    return {
        "app": "ДКД",
        "api_version": core.APP_VERSION,
        "android_version_code": version_code,
        "android_version_name": os.getenv("ANDROID_VERSION_NAME", "0.7.0"),
        "android_release_url": os.getenv(
            "ANDROID_RELEASE_URL",
            "https://github.com/NikolasConnor/dkd-miniapp/releases/latest"
        ),
        "android_update_message": os.getenv(
            "ANDROID_UPDATE_MESSAGE",
            "Обновление интерфейса ДКД готовится. Уведомление появится после публикации проверенной сборки."
        ),
    }


# ----------------------------------------------------------------------------
# Личные уведомления
# ----------------------------------------------------------------------------


# ----------------------------------------------------------------------------
# Личные уведомления
# ----------------------------------------------------------------------------


@app.get("/api/notifications")
def get_notifications(user: dict = Depends(auth_user)):
    return core.list_notifications(user)


class NotificationRead(BaseModel):
    notification_id: int = Field(gt=0)


@app.post("/api/notifications/read")
def read_notification(payload: NotificationRead, user: dict = Depends(auth_user)):
    return core.mark_notification_read(user, payload.notification_id)


@app.post("/api/notifications/read-all")
def read_all_notifications(user: dict = Depends(auth_user)):
    return core.mark_all_notifications_read(user)


# ----------------------------------------------------------------------------
# Профиль
# ----------------------------------------------------------------------------


class ProfileUpdate(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)


class ProfileGenderUpdate(BaseModel):
    gender: str = Field(default="", max_length=16)


class MarriageProposal(BaseModel):
    partner_user_id: int


class MarriageDecision(BaseModel):
    accept: bool


class DivorceDecision(BaseModel):
    accept: bool


class CourtCaseCreate(BaseModel):
    respondent_user_id: int
    title: str = Field(min_length=4, max_length=160)
    claim: str = Field(min_length=20, max_length=8000)


class CourtResponseCreate(BaseModel):
    response_text: str = Field(min_length=20, max_length=8000)


class CourtAppealCreate(BaseModel):
    grounds: str = Field(min_length=20, max_length=5000)


class AvatarUpdate(BaseModel):
    avatar_emoji: str = Field(min_length=1, max_length=16)


@app.get("/api/profile")
def get_profile(user: dict = Depends(auth_user)):
    return {"profile": core.build_profile(user)}


@app.patch("/api/profile")
def update_profile(payload: ProfileUpdate, user: dict = Depends(auth_user)):
    return {"ok": True, "profile": core.update_profile_name(user, payload.full_name)}


@app.patch("/api/profile/gender")
def update_profile_gender(payload: ProfileGenderUpdate, user: dict = Depends(auth_user)):
    return {"ok": True, "profile": core.update_profile_gender(user, payload.gender)}


@app.patch("/api/profile/avatar")
def update_profile_avatar(payload: AvatarUpdate, user: dict = Depends(auth_user)):
    return {"ok": True, "profile": core.update_profile_avatar(user, payload.avatar_emoji)}


# ----------------------------------------------------------------------------
# Паспорт и заявления
# ----------------------------------------------------------------------------


@app.get("/api/passport")
def get_passport(user: dict = Depends(auth_user)):
    return core.my_passport(user)


class ApplicationCreate(BaseModel):
    kind: str = Field(pattern="^(citizenship|other)$")
    full_name: str = Field(min_length=2, max_length=120)
    details: str = Field(default="", max_length=5000)


@app.get("/api/applications")
def list_my_applications(user: dict = Depends(auth_user)):
    return {"applications": core.list_my_applications(user["id"])}


@app.post("/api/applications")
def create_application(payload: ApplicationCreate, user: dict = Depends(auth_user)):
    return {"ok": True, "application": core.create_application(user, payload.kind, payload.full_name, payload.details)}


# ----------------------------------------------------------------------------
# Документы, новости
# ----------------------------------------------------------------------------


@app.get("/api/documents")
def get_documents(user: dict = Depends(auth_user)):
    return core.list_documents(user, core.is_admin(user))


# ----------------------------------------------------------------------------
# Социальная сеть: лента, публикации, комментарии и реакции
# ----------------------------------------------------------------------------

class SocialPostCreate(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


class SocialCommentCreate(BaseModel):
    body: str = Field(min_length=1, max_length=2000)
    parent_comment_id: int | None = Field(default=None, ge=1)

class SocialRepostCreate(BaseModel):
    caption: str = Field(default="", max_length=5000)


@app.get("/api/social/feed")
def social_feed(before_id: int | None = None, limit: int = 20,
                search: str = "", following_only: bool = False,
                saved_only: bool = False, user: dict = Depends(auth_user)):
    return {"posts": core.list_social_feed(user, before_id=before_id, limit=limit,
                                           search=search, following_only=following_only,
                                           saved_only=saved_only)}


@app.post("/api/social/posts")
def social_create_post(payload: SocialPostCreate, user: dict = Depends(auth_user)):
    return {"ok": True, "post": core.create_social_post(user, payload.body)}


@app.post("/api/social/posts/media")
async def social_create_post_with_media(
    body: str = Form(default=""),
    file: UploadFile = File(...),
    user: dict = Depends(auth_user),
):
    data = await file.read(50 * 1024 * 1024 + 1)
    if len(data) > 50 * 1024 * 1024:
        raise DKDError(413, "Файл должен быть не больше 50 МБ.")
    return {"ok": True, "post": core.create_social_post_with_media(
        user, body, data, file.filename or "upload"
    )}


@app.post("/api/social/posts/{post_id}/repost")
def social_repost(post_id: int, payload: SocialRepostCreate,
                  user: dict = Depends(auth_user)):
    return {"ok": True, "post": core.create_social_repost(user, post_id, payload.caption)}


@app.get("/api/social/posts/{post_id}/media/{media_id}")
def social_get_post_media(post_id: int, media_id: int, user: dict = Depends(auth_user)):
    data, mime = core.get_social_post_media(user, post_id, media_id)
    return Response(content=data, media_type=mime, headers={
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    })


class SocialContentEdit(BaseModel):
    body: str = Field(min_length=1, max_length=5000)


@app.patch("/api/social/posts/{post_id}")
def social_edit_post(post_id: int, payload: SocialContentEdit,
                     user: dict = Depends(auth_user)):
    return core.edit_own_social_post(user, post_id, payload.body)


@app.post("/api/social/posts/{post_id}/comments")
def social_create_comment(post_id: int, payload: SocialCommentCreate,
                          user: dict = Depends(auth_user)):
    return {"ok": True, "comment": core.create_social_comment(
        user, post_id, payload.body, payload.parent_comment_id
    )}


class SocialReportCreate(BaseModel):
    reason: str = Field(default="other", max_length=32)
    details: str = Field(default="", max_length=2000)


@app.get("/api/social/posts/{post_id}/comments")
def social_list_comments(post_id: int, user: dict = Depends(auth_user)):
    return {"comments": core.list_social_comments(user, post_id)}


@app.post("/api/social/posts/{post_id}/report")
def social_report_post(post_id: int, payload: SocialReportCreate,
                       user: dict = Depends(auth_user)):
    return core.report_social_post(user, post_id, payload.reason, payload.details)



@app.post("/api/social/comments/{comment_id}/report")
def social_report_comment(comment_id: int, payload: SocialReportCreate,
                          user: dict = Depends(auth_user)):
    return core.report_social_comment(user, comment_id, payload.reason, payload.details)


@app.delete("/api/social/posts/{post_id}")
def social_delete_post(post_id: int, user: dict = Depends(auth_user)):
    return core.delete_own_social_post(user, post_id)


@app.patch("/api/social/comments/{comment_id}")
def social_edit_comment(comment_id: int, payload: SocialContentEdit,
                        user: dict = Depends(auth_user)):
    return core.edit_own_social_comment(user, comment_id, payload.body)


@app.delete("/api/social/comments/{comment_id}")
def social_delete_comment(comment_id: int, user: dict = Depends(auth_user)):
    return core.delete_own_social_comment(user, comment_id)


@app.get("/api/admin/social/reports")
def admin_social_reports(status: str = "open", user: dict = Depends(admin_user)):
    return {"reports": core.admin_list_social_reports(user, status)}


class SocialReportReview(BaseModel):
    status: str = Field(pattern="^(reviewing|resolved|dismissed)$")
    action: str = Field(default="none", pattern="^(none|hide)$")


@app.patch("/api/admin/social/reports/{report_id}")
def admin_review_social_report(report_id: int, payload: SocialReportReview,
                               user: dict = Depends(admin_user)):
    return core.admin_review_social_report(user, report_id, payload.status, payload.action)


@app.post("/api/social/profiles/{target_user_id}/block")
def social_toggle_block(target_user_id: int, user: dict = Depends(auth_user)):
    return core.toggle_social_block(user, target_user_id)


@app.post("/api/social/posts/{post_id}/reaction")
def social_toggle_reaction(post_id: int, user: dict = Depends(auth_user)):
    return core.toggle_social_reaction(user, post_id)


@app.post("/api/social/posts/{post_id}/save")
def social_toggle_save(post_id: int, user: dict = Depends(auth_user)):
    return core.toggle_social_save(user, post_id)


class SocialProfileUpdate(BaseModel):
    bio: str = Field(default="", max_length=280)
    show_connections: bool | None = None
    is_private: bool | None = None


@app.get("/api/social/profiles/{target_user_id}")
def social_get_profile(target_user_id: int, user: dict = Depends(auth_user)):
    return {"profile": core.get_social_profile(user, target_user_id)}


@app.patch("/api/social/profile")
def social_update_profile(payload: SocialProfileUpdate, user: dict = Depends(auth_user)):
    return {"ok": True, "profile": core.update_social_profile(
        user, payload.bio, payload.show_connections, payload.is_private
    )}


@app.post("/api/social/profiles/{target_user_id}/follow")
def social_toggle_follow(target_user_id: int, user: dict = Depends(auth_user)):
    return core.toggle_social_follow(user, target_user_id)


@app.get("/api/social/follow-requests")
def social_follow_requests(user: dict = Depends(auth_user)):
    return {"requests": core.list_social_follow_requests(user)}


@app.post("/api/social/follow-requests/{requester_user_id}/approve")
def social_approve_follow_request(requester_user_id: int, user: dict = Depends(auth_user)):
    return core.review_social_follow_request(user, requester_user_id, True)


@app.post("/api/social/follow-requests/{requester_user_id}/reject")
def social_reject_follow_request(requester_user_id: int, user: dict = Depends(auth_user)):
    return core.review_social_follow_request(user, requester_user_id, False)


@app.post("/api/social/profile/cover")
async def social_upload_cover(file: UploadFile = File(...), user: dict = Depends(auth_user)):
    data = await file.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise DKDError(413, "Обложка должна быть не больше 8 МБ.")
    return core.set_social_cover(user, data, file.filename or "cover")


@app.get("/api/social/profiles/{target_user_id}/cover")
def social_get_cover(target_user_id: int, user: dict = Depends(auth_user)):
    data, mime = core.get_social_cover(user, target_user_id)
    return Response(content=data, media_type=mime,
                    headers={"Cache-Control": "private, max-age=300",
                             "X-Content-Type-Options": "nosniff"})



# Direct and group chats
class ChatDirectCreate(BaseModel):
    target_user_id: int = Field(gt=0)

class ChatGroupCreate(BaseModel):
    title: str = Field(min_length=2, max_length=80)
    member_ids: list[int] = Field(default_factory=list, max_length=49)

class ChatMessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)
    reply_to_message_id: int | None = Field(default=None, gt=0)

class ChatMembersAdd(BaseModel):
    member_ids: list[int] = Field(min_length=1, max_length=20)

@app.get("/api/chats/people")
def chats_people(search: str = "", user: dict = Depends(auth_user)):
    return {"people": core.list_chat_people(user, search)}

@app.get("/api/chats")
def chats_list(user: dict = Depends(auth_user)):
    return {"chats": core.list_chats(user)}

@app.post("/api/chats/direct")
def chats_create_direct(payload: ChatDirectCreate, user: dict = Depends(auth_user)):
    return core.create_direct_chat(user, payload.target_user_id)

@app.post("/api/chats/groups")
def chats_create_group(payload: ChatGroupCreate, user: dict = Depends(auth_user)):
    return core.create_group_chat(user, payload.title, payload.member_ids)

@app.get("/api/chats/{conversation_id}/messages")
def chats_messages(conversation_id: int, before_id: int | None = None,
                   limit: int = 50, search: str = "", user: dict = Depends(auth_user)):
    return {"messages": core.list_chat_messages(
        user, conversation_id, before_id, limit, search
    )}

@app.post("/api/chats/{conversation_id}/messages")
def chats_send_message(conversation_id: int, payload: ChatMessageCreate,
                       user: dict = Depends(auth_user)):
    return core.send_chat_message(
        user, conversation_id, payload.body, payload.reply_to_message_id
    )


class ChatMessageEdit(BaseModel):
    body: str = Field(min_length=1, max_length=4000)

@app.patch("/api/chats/{conversation_id}/messages/{message_id}")
def chats_edit_message(conversation_id: int, message_id: int,
                       payload: ChatMessageEdit, user: dict = Depends(auth_user)):
    return core.edit_chat_message(user, conversation_id, message_id, payload.body)

@app.delete("/api/chats/{conversation_id}/messages/{message_id}")
def chats_delete_message(conversation_id: int, message_id: int,
                         user: dict = Depends(auth_user)):
    return core.delete_chat_message(user, conversation_id, message_id)


@app.post("/api/chats/{conversation_id}/media")
async def chats_send_media(
    conversation_id: int,
    file: UploadFile = File(...),
    body: str = Form(default=""),
    user: dict = Depends(auth_user),
):
    data = await file.read(25 * 1024 * 1024 + 1)
    if len(data) > 25 * 1024 * 1024:
        raise DKDError(413, "Вложение должно быть не больше 25 МБ.")
    return core.create_chat_message_with_media(
        user, conversation_id, body, data, file.filename or "upload"
    )


@app.get("/api/chats/{conversation_id}/media/{media_id}")
def chats_get_media(conversation_id: int, media_id: int,
                    user: dict = Depends(auth_user)):
    data, mime = core.get_chat_message_media(user, conversation_id, media_id)
    return Response(content=data, media_type=mime, headers={
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
        "Content-Disposition": "inline",
    })

@app.post("/api/chats/{conversation_id}/read")
def chats_mark_read(conversation_id: int, user: dict = Depends(auth_user)):
    return core.mark_chat_read(user, conversation_id)

@app.post("/api/chats/{conversation_id}/leave")
def chats_leave(conversation_id: int, user: dict = Depends(auth_user)):
    return core.leave_chat(user, conversation_id)

@app.post("/api/chats/{conversation_id}/members")
def chats_add_members(conversation_id: int, payload: ChatMembersAdd,
                      user: dict = Depends(auth_user)):
    return core.add_chat_members(user, conversation_id, payload.member_ids)
class ChatMemberRoleChange(BaseModel):
    user_id: int = Field(gt=0)
    role: str = Field(pattern="^(admin|member)$")

class ChatMemberRemove(BaseModel):
    user_id: int = Field(gt=0)

class ChatOwnershipTransfer(BaseModel):
    new_owner_user_id: int = Field(gt=0)

@app.patch("/api/chats/{conversation_id}/members/role")
def chats_change_member_role(conversation_id: int, payload: ChatMemberRoleChange,
                             user: dict = Depends(auth_user)):
    return core.set_chat_member_role(user, conversation_id, payload.user_id, payload.role)

@app.delete("/api/chats/{conversation_id}/members")
def chats_remove_member(conversation_id: int, payload: ChatMemberRemove,
                        user: dict = Depends(auth_user)):
    return core.remove_chat_member(user, conversation_id, payload.user_id)

@app.post("/api/chats/{conversation_id}/ownership")
def chats_transfer_ownership(conversation_id: int, payload: ChatOwnershipTransfer,
                             user: dict = Depends(auth_user)):
    return core.transfer_chat_ownership(user, conversation_id, payload.new_owner_user_id)



# Закон №3: регистрация брака, развод и Суд ДКД
@app.get("/api/family")
def family_list(user: dict = Depends(auth_user)):
    return core.list_marriages(user)


@app.post("/api/family/proposals")
def family_propose(payload: MarriageProposal, user: dict = Depends(auth_user)):
    return core.propose_marriage(user, payload.partner_user_id)


@app.post("/api/family/proposals/{marriage_id}/decision")
def family_decide(marriage_id: int, payload: MarriageDecision, user: dict = Depends(auth_user)):
    return core.decide_marriage(user, marriage_id, payload.accept)


@app.post("/api/family/{marriage_id}/divorce")
def family_divorce(marriage_id: int, user: dict = Depends(auth_user)):
    return core.request_divorce(user, marriage_id)


@app.post("/api/family/{marriage_id}/divorce/decision")
def family_divorce_decision(marriage_id: int, payload: DivorceDecision, user: dict = Depends(auth_user)):
    return core.decide_divorce(user, marriage_id, payload.accept)


@app.get("/api/court/cases")
def court_cases(user: dict = Depends(auth_user)):
    return core.list_court_cases(user)


@app.post("/api/court/cases")
def court_file_case(payload: CourtCaseCreate, user: dict = Depends(auth_user)):
    return core.file_court_case(user, payload.respondent_user_id, payload.title, payload.claim)


@app.post("/api/court/cases/{case_id}/response")
def court_respond(case_id: int, payload: CourtResponseCreate, user: dict = Depends(auth_user)):
    return core.respond_court_case(user, case_id, payload.response_text)


@app.post("/api/court/cases/{case_id}/appeals")
def court_appeal(case_id: int, payload: CourtAppealCreate, user: dict = Depends(auth_user)):
    return core.appeal_court_case(user, case_id, payload.grounds)


@app.get("/api/court/archive")
def court_archive(user: dict = Depends(auth_user)):
    core._require_citizen(user)
    return core.list_public_court_decisions()


@app.get("/api/news")
def get_news(user: dict = Depends(auth_user)):
    return {"news": core.list_news()}


@app.get("/api/news/{news_id}/media")
def get_news_media(news_id: int, user: dict = Depends(auth_user)):
    media = core.get_news_media(news_id)
    if not media:
        raise DKDError(404, "Медиафайл новости недоступен.")
    content, media_type = media
    from fastapi.responses import Response
    return Response(content=content, media_type=media_type,
                    headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


# ----------------------------------------------------------------------------
# Партии
# ----------------------------------------------------------------------------


class PartyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    emoji: str = Field(default="🎭", max_length=8)
    description: str = Field(default="", max_length=1000)


class PartyApplicationCreate(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    emoji: str = Field(default="🎭", max_length=8)
    description: str = Field(default="", max_length=1000)


@app.post("/api/parties/applications")
def submit_party_application(payload: PartyApplicationCreate, user: dict = Depends(auth_user)):
    return {"ok": True, "application": core.create_party_application(
        user, payload.name, payload.emoji, payload.description
    )}


@app.get("/api/parties")
def get_parties(user: dict = Depends(auth_user)):
    return core.list_parties(user, core.is_admin(user))


@app.post("/api/parties")
def create_party(payload: PartyCreate, user: dict = Depends(auth_user)):
    # Public party creation must pass through presidential approval.
    return {"ok": True, "application": core.create_party_application(
        user, payload.name, payload.emoji, payload.description
    )}


class PartySettingsUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    emoji: str = Field(default="🎭", max_length=8)
    description: str = Field(default="", max_length=1000)
    color: str = Field(pattern="^#[0-9A-Fa-f]{6}$")


@app.put("/api/parties/{party_id}")
def update_party_settings(party_id: int, payload: PartySettingsUpdate, user: dict = Depends(auth_user)):
    return {"ok": True, "party": core.update_party_settings(user, party_id, payload.name, payload.emoji, payload.description, payload.color, core.is_admin(user))}


@app.post("/api/parties/leave")
def leave_party(user: dict = Depends(auth_user)):
    return core.leave_party(user)


@app.post("/api/parties/{party_id}/join")
def join_party(party_id: int, user: dict = Depends(auth_user)):
    return core.join_party(user, party_id)


@app.delete("/api/parties/{party_id}/members/{member_id}")
def kick_member(party_id: int, member_id: int, user: dict = Depends(auth_user)):
    return core.kick_member(user, core.is_admin(user), party_id, member_id)


@app.delete("/api/parties/{party_id}")
def disband_party(party_id: int, user: dict = Depends(auth_user)):
    return core.disband_party(user, core.is_admin(user), party_id)



class AdminPartyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=60)
    emoji: str = Field(default="🎭", max_length=8)
    description: str = Field(default="", max_length=1000)
    color: str = Field(default="#4169e1", pattern="^#[0-9A-Fa-f]{6}$")
    leader_telegram_id: int = Field(gt=0)
    leader_full_name: str = Field(min_length=2, max_length=120)


class AdminPartyMember(BaseModel):
    telegram_id: int = Field(gt=0)
    full_name: str = Field(min_length=2, max_length=120)


@app.post("/api/admin/parties")
def admin_create_party(payload: AdminPartyCreate, user: dict = Depends(admin_user)):
    return core.admin_create_party(user["id"], payload.name, payload.emoji, payload.description,
                                   payload.color, payload.leader_telegram_id, payload.leader_full_name)


@app.post("/api/admin/parties/{party_id}/members")
def admin_add_party_member(party_id: int, payload: AdminPartyMember, user: dict = Depends(admin_user)):
    return core.admin_add_party_member(user["id"], party_id, payload.telegram_id, payload.full_name)


@app.put("/api/admin/parties/{party_id}/leader")
def admin_set_party_leader(party_id: int, payload: AdminPartyMember, user: dict = Depends(admin_user)):
    return core.admin_set_party_leader(user["id"], party_id, payload.telegram_id, payload.full_name)


class AdminDumaPartyTemplateSubmit(BaseModel):
    party_id: int = Field(gt=0)
    candidate_user_ids: list[int] = Field(min_length=1, max_length=50)


@app.get("/api/admin/duma/parties/{party_id}/template")
def admin_get_duma_party_template(party_id: int, user: dict = Depends(admin_user)):
    return core.admin_get_duma_party_template(party_id)


@app.put("/api/admin/duma/party-template")
def admin_save_duma_party_template(payload: AdminDumaPartyTemplateSubmit,
                                   user: dict = Depends(admin_user)):
    return core.admin_save_duma_party_template(user["id"], payload.party_id, payload.candidate_user_ids)


class PastElectionResult(BaseModel):
    option: str = Field(min_length=1, max_length=200)
    votes: int = Field(ge=0)


class PastElectionCreate(BaseModel):
    kind: str = Field(pattern="^(president|presidential|duma)$")
    title: str = Field(min_length=3, max_length=160)
    election_date: str = Field(min_length=10, max_length=40)
    results: list[PastElectionResult] = Field(min_length=2, max_length=50)
    term_start: str | None = None
    term_end: str | None = None



class AdminCastVote(BaseModel):
    kind: str = Field(pattern="^(presidential|duma)$")
    election_id: int = Field(gt=0)
    telegram_id: int = Field(gt=0)
    option: str = Field(min_length=1, max_length=200)


@app.post("/api/admin/elections/cast-vote")
def admin_cast_vote(payload: AdminCastVote, user: dict = Depends(admin_user)):
    return core.admin_cast_vote(user["id"], payload.kind, payload.election_id, payload.telegram_id, payload.option)


@app.post("/api/admin/elections/reset")
def admin_reset_elections(user: dict = Depends(admin_user)):
    return core.admin_reset_elections(user["id"])


@app.get("/api/admin/election-history")
def admin_election_history(user: dict = Depends(admin_user)):
    return {"elections": core.admin_list_election_history()}


@app.post("/api/admin/election-history")
def admin_create_past_election(payload: PastElectionCreate, user: dict = Depends(admin_user)):
    return core.admin_add_past_election(user["id"], payload.kind, payload.title, payload.election_date,
                                        [item.model_dump() for item in payload.results],
                                        payload.term_start, payload.term_end)


# ----------------------------------------------------------------------------
# Выборы
# ----------------------------------------------------------------------------


class CastVote(BaseModel):
    option: str = Field(min_length=1, max_length=200)


@app.get("/api/votes")
def get_votes(user: dict = Depends(auth_user)):
    return core.list_elections(user["id"])


@app.post("/api/votes/{kind}/{election_id}/cast")
def cast_vote(kind: str, election_id: int, payload: CastVote, user: dict = Depends(auth_user)):
    return core.cast_vote(user, kind, election_id, payload.option)


# ----------------------------------------------------------------------------
# Президент
# ----------------------------------------------------------------------------


@app.get("/api/president/status")
def president_status(user: dict = Depends(auth_user)):
    term = core.president_term_status(user)
    return {"is_president": core.is_president(user), "is_admin": core.is_admin(user), "term": term}


class DecreeCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    text: str = Field(min_length=1, max_length=20000)
    secret_for_user_id: int | None = Field(default=None, gt=0)


class DecreeExecutionUpdate(BaseModel):
    status: str = Field(pattern="^(in_progress|completed|suspended)$")
    note: str = Field(default="", max_length=2000)


@app.get("/api/president/decrees")
def president_list_decrees(user: dict = Depends(president_user)):
    return core.president_list_decrees(user["id"])


@app.patch("/api/president/decrees/{decree_id}/execution")
def president_update_decree_execution(decree_id: int, payload: DecreeExecutionUpdate,
                                      user: dict = Depends(president_user)):
    return core.president_update_decree_execution(user["id"], decree_id, payload.status, payload.note)


@app.get("/api/president/activity")
def president_activity(user: dict = Depends(president_user)):
    return core.president_list_activity(user["id"])


@app.post("/api/president/parliament/dissolve")
def president_dissolve_parliament(user: dict = Depends(president_user)):
    return core.president_dissolve_parliament(user["id"])


@app.post("/api/president/decrees")
def president_create_decree(payload: DecreeCreate, user: dict = Depends(president_user)):
    return {"ok": True, "decree": core.publish_decree(user["id"], payload.title, payload.text, payload.secret_for_user_id)}


class PresidentApplicationDecision(BaseModel):
    status: str = Field(pattern="^(approved|rejected)$")
    note: str = Field(default="", max_length=2000)


class PresidentRoleAssignment(BaseModel):
    subject_id: int = Field(gt=0)
    role_id: int = Field(gt=0)
    assigned: bool = True


class PresidentElectionCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    starts_at: str
    ends_at: str


class PresidentLawCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=20000)


class PresidentLawDecision(BaseModel):
    status: str = Field(pattern="^(signed|vetoed)$")


@app.get("/api/president/subjects")
def president_subjects(user: dict = Depends(president_user)):
    return core.president_list_subjects()


@app.put("/api/president/roles")
def president_assign_role(payload: PresidentRoleAssignment, user: dict = Depends(president_user)):
    return core.president_assign_role(user["id"], payload.subject_id, payload.role_id, payload.assigned)


@app.get("/api/president/applications")
def president_applications(user: dict = Depends(president_user)):
    return {"applications": core.admin_list_applications()}


@app.patch("/api/president/applications/{application_id}")
def president_review_application(application_id: int, payload: PresidentApplicationDecision,
                                user: dict = Depends(president_user)):
    return core.president_review_application(user["id"], application_id, payload.status, payload.note)


@app.post("/api/president/elections/duma")
def president_create_duma_election(payload: PresidentElectionCreate, user: dict = Depends(president_user)):
    return {"ok": True, "election": core.president_create_duma_election(user["id"], payload.title, payload.starts_at, payload.ends_at)}


@app.post("/api/president/elections/duma/{election_id}/close")
def president_close_duma_election(election_id: int, user: dict = Depends(president_user)):
    return core.president_close_duma_election(user["id"], election_id)

@app.get("/api/elections/duma/party-lists")
def duma_party_lists(user: dict = Depends(auth_user)):
    return core.list_duma_elections_for_party(user)


@app.post("/api/presidential-candidates")
def submit_presidential_candidate(user: dict = Depends(auth_user)):
    return core.submit_presidential_candidate(user)


@app.get("/api/admin/presidential-candidates")
def admin_presidential_candidates(user: dict = Depends(admin_user)):
    return {"candidates": core.list_presidential_candidates()}


class PresidentialCandidateReview(BaseModel):
    status: str = Field(pattern="^(approved|rejected)$")


@app.patch("/api/admin/presidential-candidates/{candidate_user_id}")
def review_presidential_candidate(candidate_user_id: int, payload: PresidentialCandidateReview,
                                 user: dict = Depends(admin_user)):
    return core.review_presidential_candidate(user["id"], candidate_user_id, payload.status)


class DumaPartyListSubmit(BaseModel):
    candidates: list[str] = Field(min_length=1, max_length=50)


class DumaPartyTemplateSubmit(BaseModel):
    candidate_user_ids: list[int] = Field(min_length=1, max_length=50)


@app.get("/api/elections/duma/party-template")
def get_duma_party_template(user: dict = Depends(auth_user)):
    return core.get_duma_party_template(user)


@app.put("/api/elections/duma/party-template")
def save_duma_party_template(payload: DumaPartyTemplateSubmit, user: dict = Depends(auth_user)):
    return core.save_duma_party_template(user, payload.candidate_user_ids)


@app.post("/api/elections/duma/{election_id}/party-list")
def submit_duma_party_list(election_id: int, payload: DumaPartyListSubmit, user: dict = Depends(auth_user)):
    return core.submit_duma_party_list(user, election_id, payload.candidates)


@app.post("/api/admin/elections/duma/{election_id}/close")
def admin_close_duma_election(election_id: int, user: dict = Depends(admin_user)):
    return core.admin_close_duma_election(user["id"], election_id)


@app.get("/api/president/laws")
def president_list_laws(user: dict = Depends(president_user)):
    return core.president_list_laws(user["id"])


@app.post("/api/president/laws")
def president_publish_law(payload: PresidentLawCreate, user: dict = Depends(president_user)):
    return {"ok": True, "law": core.president_publish_law(user["id"], payload.title, payload.description)}


@app.patch("/api/president/laws/{law_id}")
def president_decide_law(law_id: int, payload: PresidentLawDecision, user: dict = Depends(president_user)):
    return {"ok": True, "law": core.president_set_law_status(user["id"], law_id, payload.status)}


class DumaSessionCreate(BaseModel):
    title: str = Field(min_length=2, max_length=160)


class DumaLawCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: str = Field(min_length=1, max_length=20000)


class DumaLawVote(BaseModel):
    vote: str = Field(pattern="^(for|against)$")


@app.get("/api/parliament-roster")
def parliament_roster(user: dict = Depends(auth_user)):
    return core.public_duma_roster()


@app.get("/api/duma/constitutional-status")
def duma_constitutional_status(user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return core.duma_constitutional_status(user)


class ParliamentaryPresidentialElectionCreate(BaseModel):
    ends_at: str = Field(min_length=16, max_length=40)


@app.post("/api/duma/presidential-election")
def duma_call_presidential_election(payload: ParliamentaryPresidentialElectionCreate, user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return core.duma_call_presidential_election(user["id"], payload.ends_at)


class ImpeachmentProposal(BaseModel):
    reason: str = Field(min_length=10, max_length=3000)


class ImpeachmentVote(BaseModel):
    vote: str = Field(pattern="^(for|against)$")


@app.post("/api/duma/impeachment")
def duma_propose_impeachment(payload: ImpeachmentProposal, user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return core.duma_propose_impeachment(user["id"], payload.reason)


@app.post("/api/duma/impeachment/vote")
def duma_vote_impeachment(payload: ImpeachmentVote, user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return core.duma_vote_impeachment(user["id"], payload.vote)


@app.get("/api/duma")
def duma_list(user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return core.duma_list(user)


@app.post("/api/duma/sessions")
def duma_open_session(payload: DumaSessionCreate, user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return {"ok": True, "session": core.duma_open_session(user["id"], payload.title)}


@app.post("/api/duma/sessions/{session_id}/close")
def duma_close_session(session_id: int, user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return core.duma_close_session(user["id"], session_id)


@app.post("/api/duma/sessions/{session_id}/laws")
def duma_submit_law(session_id: int, payload: DumaLawCreate, user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return {"ok": True, "law": core.duma_submit_law(user["id"], session_id, payload.title, payload.description)}


@app.post("/api/duma/laws/{law_id}/attachments")
async def duma_upload_bill_attachment(law_id: int, file: UploadFile = File(...),
                                      user: dict = Depends(auth_user)):
    core.require_deputy(user)
    data = await file.read(50 * 1024 * 1024 + 1)
    if len(data) > 50 * 1024 * 1024:
        raise DKDError(413, "Размер файла не должен превышать 50 МБ.")
    return {"ok": True, "attachment": core.upload_duma_bill_attachment(
        user["id"], law_id, data, file.filename or "attachment", file.content_type or ""
    )}


@app.get("/api/duma/laws/{law_id}/attachments/{attachment_id}")
def duma_get_bill_attachment(law_id: int, attachment_id: int, user: dict = Depends(auth_user)):
    data, mime, filename = core.get_duma_bill_attachment(user["id"], law_id, attachment_id)
    from urllib.parse import quote
    safe_inline = (mime == "application/pdf" or
                   mime in ("image/jpeg", "image/png", "image/gif", "image/webp", "image/avif", "image/bmp") or
                   mime.startswith("audio/") or mime.startswith("video/") or
                   mime in ("text/plain", "text/csv", "application/json"))
    disposition = "inline" if safe_inline else "attachment"
    return Response(content=data, media_type=mime, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename)}",
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
    })


@app.post("/api/duma/laws/{law_id}/vote")
def duma_vote_law(law_id: int, payload: DumaLawVote, user: dict = Depends(auth_user)):
    core.require_deputy(user)
    return core.duma_vote_law(user["id"], law_id, payload.vote)


# ----------------------------------------------------------------------------
# Администратор
# ----------------------------------------------------------------------------


class ClaimAdmin(BaseModel):
    code: str = Field(min_length=8, max_length=256)


@app.post("/api/admin/claim")
def claim_admin(payload: ClaimAdmin, user: dict = Depends(auth_user)):
    # Единственный admin-маршрут без admin_user: им как раз назначают первого администратора.
    # Защита: одноразовый код ADMIN_BOOTSTRAP_CODE, лимит попыток, закрывается после назначения.
    return core.claim_admin(user, payload.code)


@app.get("/api/admin/status")
def admin_status(user: dict = Depends(auth_user)):
    return core.admin_status(user)


@app.get("/api/admin/diagnostics")
def admin_diagnostics(user: dict = Depends(admin_user)):
    return {"tables": core.diagnostics()}


@app.get("/api/admin/applications")
def admin_list_applications(user: dict = Depends(admin_user)):
    return {"applications": core.admin_list_applications()}


class ApplicationReview(BaseModel):
    status: str = Field(pattern="^(approved|rejected)$")
    review_note: str = Field(default="", max_length=2000)


@app.patch("/api/admin/applications/{application_id}")
def admin_review_application(application_id: int, payload: ApplicationReview, user: dict = Depends(admin_user)):
    return core.review_application(user["id"], application_id, payload.status, payload.review_note)


@app.get("/api/admin/subjects")
def admin_subjects(user: dict = Depends(admin_user)):
    return core.admin_list_subjects()


class RoleCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    emoji: str = Field(default="👤", max_length=12)


@app.post("/api/admin/roles")
def admin_create_role(payload: RoleCreate, user: dict = Depends(admin_user)):
    return {"ok": True, "role": core.admin_create_role(user["id"], payload.name, payload.emoji)}


class AssignRole(BaseModel):
    role_id: int
    assigned: bool = True


@app.put("/api/admin/subjects/{subject_id}/roles")
def admin_assign_role(subject_id: int, payload: AssignRole, user: dict = Depends(admin_user)):
    return core.admin_assign_role(user["id"], subject_id, payload.role_id, payload.assigned)


class CitizenUpdate(BaseModel):
    is_citizen: bool


@app.patch("/api/admin/subjects/{subject_id}/citizenship")
def admin_set_citizenship(subject_id: int, payload: CitizenUpdate, user: dict = Depends(admin_user)):
    return core.admin_set_citizenship(user["id"], subject_id, payload.is_citizen)


class GrantById(BaseModel):
    telegram_id: int = Field(gt=0)
    full_name: str = Field(min_length=2, max_length=120)


@app.post("/api/admin/citizenship/by-id")
def admin_grant_by_id(payload: GrantById, user: dict = Depends(admin_user)):
    return core.admin_grant_by_telegram_id(user["id"], payload.telegram_id, payload.full_name)


class ElectionCreate(BaseModel):
    title: str = Field(min_length=3, max_length=160)
    options: list[str] = Field(min_length=2, max_length=50)
    ends_at: str | None = None


@app.post("/api/admin/elections/{kind}")
def admin_create_election(kind: str, payload: ElectionCreate, user: dict = Depends(admin_user)):
    return {"ok": True, "election": core.create_election(user["id"], kind, payload.title, payload.options, payload.ends_at)}


@app.post("/api/admin/elections/{kind}/{election_id}/close")
def admin_close_election(kind: str, election_id: int, user: dict = Depends(admin_user)):
    return core.close_election(user["id"], kind, election_id)


class NewsCreate(BaseModel):
    title: str = Field(default="", max_length=180)
    text: str = Field(min_length=1, max_length=10000)
    category: str = Field(default="other", pattern="^(politics|elections|government|documents|events|other)$")
    importance: str = Field(default="normal", pattern="^(normal|important|urgent)$")
    media_type: str | None = Field(default=None, pattern="^(photo|video)$")
    media_base64: str | None = Field(default=None, max_length=65000000)
    media_name: str = Field(default="news-media", max_length=180)
    scheduled_local: str | None = Field(default=None, max_length=32)


@app.post("/api/admin/news")
def admin_create_news(payload: NewsCreate, user: dict = Depends(admin_user)):
    media_bytes = None
    if payload.media_base64:
        try:
            import base64
            media_bytes = base64.b64decode(payload.media_base64, validate=True)
        except (ValueError, TypeError):
            raise DKDError(422, "Не удалось прочитать прикреплённый файл.")
    if payload.scheduled_local:
        news = core.schedule_news(user["id"], payload.text, payload.title, payload.category,
                                  payload.importance, payload.scheduled_local,
                                  payload.media_type, media_bytes, payload.media_name)
        return {"ok": True, "scheduled": True, "news": news}
    news = core.publish_news(user["id"], payload.text, payload.title, payload.category,
                             payload.importance, payload.media_type, media_bytes, payload.media_name)
    return {"ok": True, "scheduled": False, "news": news}


@app.get("/api/admin/news/scheduled")
def admin_list_scheduled_news(user: dict = Depends(admin_user)):
    return {"news": core.list_scheduled_news()}


@app.delete("/api/admin/news/scheduled/{scheduled_id}")
def admin_cancel_scheduled_news(scheduled_id: int, user: dict = Depends(admin_user)):
    return core.cancel_scheduled_news(user["id"], scheduled_id)


class NewsPreferenceUpdate(BaseModel):
    enabled: bool


@app.patch("/api/profile/news-preferences")
def update_news_preferences(payload: NewsPreferenceUpdate, user: dict = Depends(auth_user)):
    return core.update_news_notifications(user, payload.enabled)


class LawCreate(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    description: str = Field(default="", max_length=20000)


@app.post("/api/admin/laws")
def admin_create_law(payload: LawCreate, user: dict = Depends(admin_user)):
    return {"ok": True, "law": core.publish_law(user["id"], payload.title, payload.description)}


@app.get("/api/admin/laws/for-duma")
def admin_laws_for_duma(user: dict = Depends(admin_user)):
    return core.admin_law_management(user["id"])


class AdminLawDumaSubmit(BaseModel):
    law_id: int = Field(gt=0)
    session_id: int = Field(gt=0)


@app.post("/api/admin/laws/submit-to-duma")
def admin_submit_law_to_duma(payload: AdminLawDumaSubmit, user: dict = Depends(admin_user)):
    return {"ok": True, "law": core.admin_submit_law_to_duma(user["id"], payload.law_id, payload.session_id)}


class AdminDumaLawVote(BaseModel):
    deputy_id: int = Field(gt=0)
    vote: str = Field(pattern="^(for|against|abstain|not_voted)$")


@app.get("/api/admin/duma/law-votes")
def admin_get_duma_law_votes(user: dict = Depends(admin_user)):
    return core.admin_duma_law_votes(user["id"])


@app.put("/api/admin/duma/laws/{law_id}/votes")
def admin_set_duma_law_vote(law_id: int, payload: AdminDumaLawVote, user: dict = Depends(admin_user)):
    return core.admin_set_duma_law_vote(user["id"], law_id, payload.deputy_id, payload.vote)


@app.post("/api/admin/duma/laws/{law_id}/finalize-votes")
def admin_finalize_duma_law_votes(law_id: int, user: dict = Depends(admin_user)):
    return core.admin_finalize_duma_law_vote(user["id"], law_id)
