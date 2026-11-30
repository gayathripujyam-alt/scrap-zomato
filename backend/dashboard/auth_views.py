import json
import os
import requests
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")


def _verify_google_id_token(id_token: str) -> dict:
    resp = requests.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": id_token}, timeout=10)
    if resp.status_code != 200:
        raise ValueError("Invalid Google ID token")
    payload = resp.json()
    if GOOGLE_CLIENT_ID and payload.get("aud") != GOOGLE_CLIENT_ID:
        raise ValueError("Google token audience mismatch")
    if not payload.get("email"):
        raise ValueError("Google token missing email")
    return payload


@csrf_exempt
@require_POST
def google_login_view(request):
    try:
        body = json.loads(request.body.decode("utf-8"))
        id_token = (body.get("id_token") or "").strip()
        if not id_token:
            return JsonResponse({"ok": False, "error": "id_token is required"}, status=400)

        profile = _verify_google_id_token(id_token)
        email = profile["email"].lower()
        base_username = email.split("@")[0][:140]
        username = (
            base_username
            if not User.objects.filter(username=base_username).exists()
            else f"{base_username}_{User.objects.count() + 1}"
        )

        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                "username": username,
                "first_name": profile.get("given_name", ""),
                "last_name": profile.get("family_name", ""),
            },
        )
        login(request, user)
        return JsonResponse(
            {
                "ok": True,
                "auth_method": "google",
                "created": created,
                "user": {"id": user.id, "username": user.username, "email": user.email},
            }
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


@csrf_exempt
@require_POST
def manual_login_view(request):
    try:
        body = json.loads(request.body.decode("utf-8"))
        identifier = (body.get("username") or body.get("email") or "").strip()
        password = body.get("password") or ""
        if not identifier or not password:
            return JsonResponse({"ok": False, "error": "Username/email and password are required"}, status=400)

        user_obj = User.objects.filter(email__iexact=identifier).first()
        username = user_obj.username if user_obj else identifier
        user = authenticate(request, username=username, password=password)
        if user is None:
            return JsonResponse({"ok": False, "error": "Invalid credentials"}, status=401)

        login(request, user)
        return JsonResponse(
            {
                "ok": True,
                "auth_method": "manual",
                "user": {"id": user.id, "username": user.username, "email": user.email},
            }
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


@csrf_exempt
@require_POST
def manual_register_view(request):
    try:
        body = json.loads(request.body.decode("utf-8"))
        username = (body.get("username") or "").strip()
        email = (body.get("email") or "").strip().lower()
        password = body.get("password") or ""
        if not username or not email or not password:
            return JsonResponse({"ok": False, "error": "username, email, and password are required"}, status=400)
        if User.objects.filter(username=username).exists() or User.objects.filter(email=email).exists():
            return JsonResponse({"ok": False, "error": "User already exists"}, status=409)

        user = User.objects.create_user(username=username, email=email, password=password)
        login(request, user)
        return JsonResponse(
            {
                "ok": True,
                "auth_method": "manual_register",
                "user": {"id": user.id, "username": user.username, "email": user.email},
            },
            status=201,
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


@csrf_exempt
@require_POST
def logout_view(request):
    logout(request)
    return JsonResponse({"ok": True})


@require_GET
def session_status_view(request):
    if not request.user.is_authenticated:
        return JsonResponse({"authenticated": False, "user": None})
    return JsonResponse(
        {
            "authenticated": True,
            "user": {
                "id": request.user.id,
                "username": request.user.username,
                "email": request.user.email,
            },
        }
    )
