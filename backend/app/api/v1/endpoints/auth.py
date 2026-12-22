"""
OpsPilot – Authentication Endpoints
=====================================
Exposes core identity and access-token endpoints under ``/api/v1/auth``:

  - ``POST /api/v1/auth/register`` – Atomic organization + first ADMIN user creation
  - ``POST /api/v1/auth/login``    – Email + password authentication -> HS256 JWT
  - ``GET  /api/v1/auth/me``       – Authenticated user profile (never exposes password_hash)

"""

from __future__ import annotations

from fastapi import APIRouter, Response, status

from app.dependencies.auth import CurrentUser, DbSession
from app.schemas.auth import (
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    RegisterResponse,
    StreamingTicketRequest,
    StreamingTicketResponse,
    TokenResponse,
)
from app.schemas.common import ErrorDetail
from app.schemas.user import UserResponse
from app.services.auth import AuthService
from app.services.streaming import issue_streaming_ticket

router = APIRouter(tags=["Authentication"])


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new organization and its initial ADMIN user",
    description=(
        "Atomically creates an organization and its first user with the ADMIN role. "
        "Rejects client-supplied role fields and duplicate emails."
    ),
    responses={
        409: {"model": ErrorDetail, "description": "Email already registered."},
        422: {"model": ErrorDetail, "description": "Validation error."},
    },
)
async def register(
    payload: RegisterRequest,
    session: DbSession,
    response: Response,
) -> RegisterResponse:
    """Register a new tenant organization and initial ADMIN account."""
    service = AuthService(session)
    response.headers["Cache-Control"] = "no-store"
    return await service.register(payload)


@router.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
    summary="Authenticate with email and password",
    description=(
        "Validates Argon2id password credentials and returns a short-lived HS256 "
        "access token bound to the user and organization. Rejects inactive users."
    ),
    responses={
        401: {"model": ErrorDetail, "description": "Invalid credentials or inactive account."},
        422: {"model": ErrorDetail, "description": "Validation error."},
    },
)
async def login(
    payload: LoginRequest,
    session: DbSession,
    response: Response,
) -> TokenResponse:
    """Authenticate an active user and return a signed HS256 access token."""
    service = AuthService(session)
    response.headers["Cache-Control"] = "no-store"
    return await service.login(payload)


@router.post("/refresh", response_model=TokenResponse)
async def refresh(payload: RefreshRequest, session: DbSession, response: Response) -> TokenResponse:
    """Rotate a refresh credential and issue a new access token."""
    response.headers["Cache-Control"] = "no-store"
    return await AuthService(session).refresh(payload.refresh_token)


@router.post(
    "/streaming-ticket",
    response_model=StreamingTicketResponse,
    status_code=status.HTTP_201_CREATED,
)
async def streaming_ticket(
    payload: StreamingTicketRequest, user: CurrentUser, response: Response
) -> StreamingTicketResponse:
    """Issue a 60-second ticket bound to an incident and the current identity."""
    response.headers["Cache-Control"] = "no-store"
    return await issue_streaming_ticket(user, payload.incident_id)


@router.get(
    "/me",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
    summary="Get current authenticated user profile",
    description="Returns safe profile details for the authenticated user. Never exposes password hashes.",
    responses={
        401: {"model": ErrorDetail, "description": "Missing, expired, or invalid JWT."},
    },
)
async def get_me(current_user: CurrentUser) -> UserResponse:
    """Return the authenticated user's safe profile."""
    return UserResponse.model_validate(current_user)
