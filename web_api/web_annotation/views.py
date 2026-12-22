# pylint: disable=too-many-lines
"""View classes for web annotation."""
import pathlib
import re
from collections.abc import Mapping
from importlib.metadata import version
from typing import Any, ClassVar, cast

from django.conf import settings
from django.contrib.auth import (
    authenticate,
    login,
    logout,
)
from django.http import HttpRequest
from django.http.response import (
    HttpResponse,
    HttpResponseRedirect,
)
from django.shortcuts import render
from django.utils import timezone
from gain import logging
from gain.utils.url_redaction import strip_url_credentials
from gain.utils.zulip_logging import zulip_logger
from rest_framework import generics, permissions, views
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import ParseError
from rest_framework.parsers import JSONParser
from rest_framework.request import QueryDict, Request
from rest_framework.response import Response

from web_annotation.authentication import WebAnnotationAuthentication
from web_annotation.messages import (
    EMAIL_ALREADY_IN_USE,
    INVALID_LOGIN_CREDENTIALS,
    RESET_LINK_EMAIL_SENT,
)
from web_annotation.serializers import ClientErrorSerializer, UserSerializer
from web_annotation.storage_paths import account_email_error
from web_annotation.throttling import (
    AccountConfirmRateThrottle,
    AnonymousClientErrorsRateThrottle,
    FirstRefusalThrottledAPIView,
    HtmlThrottledAPIView,
    LoginIdentifierRateThrottle,
    LoginRateThrottle,
    PasswordResetIdentifierRateThrottle,
    PasswordResetRateThrottle,
    RegisterRateThrottle,
    UserClientErrorsRateThrottle,
    throttled_message,
)
from web_annotation.utils import (
    PasswordForgottenForm,
    ResetPasswordForm,
    bytes_to_readable,
    calculate_used_disk_space,
    check_request_verification_path,
    convert_size,
    deauthenticate,
    non_object_body_response,
    reset_password,
    verify_user,
)

from .models import (
    AccountConfirmationCode,
    BaseVerificationCode,
    ResetPasswordCode,
    User,
    UserWrapper,
)

logger = logging.getLogger(__name__)
web_ui_logger = zulip_logger().getChild("web_ui")

# The attribute of a DRF ``Request`` that holds the Django ``HttpRequest``.
_WRAPPED_HTTP_REQUEST = "_request"


def _http_request(request: Request) -> HttpRequest:
    """Return the Django ``HttpRequest`` that a DRF ``Request`` wraps."""
    wrapped = getattr(request, _WRAPPED_HTTP_REQUEST)
    assert isinstance(wrapped, HttpRequest)
    return wrapped


class UserList(generics.ListAPIView):
    """Generic view for listing users."""
    queryset = User.objects.all()
    serializer_class = UserSerializer
    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    permission_classes: ClassVar = [permissions.IsAdminUser]


class UserDetail(generics.RetrieveAPIView):
    """Generic view for listing a user's details"""
    queryset = User.objects.all()
    serializer_class = UserSerializer
    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    permission_classes: ClassVar = [permissions.IsAdminUser]


class UserInfo(views.APIView):
    """View that returns the request session's user information."""

    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    parser_classes: ClassVar = [JSONParser]

    # The request key of each job mail setting, and its field on ``User``.
    JOB_MAIL_SETTINGS: ClassVar[dict[str, str]] = {
        "notifyOnJobSuccess": "notify_on_job_success",
        "notifyOnJobFailure": "notify_on_job_failure",
    }

    def get_user_daily_limit(self, user: User | None = None) -> int | None:
        """Return the daily job limit for a user."""
        if user is not None and user.is_superuser:
            return None
        return cast(int, settings.QUOTAS["daily_jobs"])

    def get_user_filesize_limit(self, user: User | None = None) -> str | None:
        """Return the file size limit for a user."""
        if user is not None and user.is_superuser:
            return None
        return cast(str, settings.QUOTAS["filesize"])

    def get_today_jobs_count(self, user: User) -> int:
        """Return the number of jobs a user created today."""
        today = timezone.now().replace(
            hour=0, minute=0, second=0, microsecond=0)
        return user.job_class.objects.filter(
            created__gte=today,
            owner__exact=user.pk,
        ).count()

    def get(self, request: Request) -> Response:
        """Get a user's info and limitations."""
        user = request.user
        info = {
            "loggedIn": False,
            "email": None,
            "limitations": {
                "dailyJobs": self.get_user_daily_limit(user),
                "filesize": self.get_user_filesize_limit(user),
                "todayJobsCount": self.get_today_jobs_count(user),
                "diskSpace": (
                    f"{bytes_to_readable(calculate_used_disk_space(user))}"
                    " / "
                    f"{bytes_to_readable(
                        convert_size(str(settings.QUOTAS['disk_space']))
                    )}"
                ),
            },
        }
        if user.is_authenticated:
            info["loggedIn"] = True
            info["email"] = user.email
            account = cast(UserWrapper, user).user
            for key, field in self.JOB_MAIL_SETTINGS.items():
                info[key] = getattr(account, field)

        return Response(info, views.status.HTTP_200_OK)

    def patch(self, request: Request) -> Response:
        """Change the job mail settings of the session's user."""
        if not request.user.is_authenticated:
            return Response(status=views.status.HTTP_403_FORBIDDEN)
        data = request.data
        if not isinstance(data, dict):
            return non_object_body_response()
        changes = {
            field: data[key]
            for key, field in self.JOB_MAIL_SETTINGS.items()
            if key in data
        }
        if not changes:
            return Response(
                {"error": "The body names no job mail setting"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        if any(not isinstance(value, bool) for value in changes.values()):
            return Response(
                {"error": "Each job mail setting must be true or false"},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        account = cast(UserWrapper, request.user).user
        for field, value in changes.items():
            setattr(account, field, value)
        account.save(update_fields=list(changes))
        return self.get(request)


class Logout(views.APIView):
    """View for logging out."""

    authentication_classes: ClassVar = [WebAnnotationAuthentication]

    def get(self, request: Request) -> Response:
        logout(cast(HttpRequest, request))
        request.session.flush()
        request.session.save()
        return Response(views.status.HTTP_204_NO_CONTENT)


class Login(FirstRefusalThrottledAPIView):
    """View for logging in."""
    parser_classes: ClassVar = [JSONParser]

    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    # Both axes are checked, and exceeding either answers 429: one host
    # spraying many accounts is stopped by the first, many hosts spraying one
    # account by the second (gain#694). The per-IP axis is listed first and
    # the check stops at the first refusal, so a request this host is already
    # not allowed to make does not also spend the victim's per-address
    # budget -- see FirstRefusalThrottledAPIView.
    throttle_classes: ClassVar = [
        LoginRateThrottle, LoginIdentifierRateThrottle,
    ]

    def post(self, request: Request) -> Response:
        """Log in a user."""
        if not isinstance(request.data, dict):
            return non_object_body_response()
        if "email" not in request.data:
            return Response(
                {"error": "An email is required to log in"},
                status=views.status.HTTP_400_BAD_REQUEST)
        if "password" not in request.data:
            return Response(
                {"error": "A password is required to log in"},
                status=views.status.HTTP_400_BAD_REQUEST)

        email = request.data["email"]
        password = request.data["password"]
        if not isinstance(email, str):
            return Response(
                {"error": "The email to log in must be a string"},
                status=views.status.HTTP_400_BAD_REQUEST)
        if not isinstance(password, str):
            return Response(
                {"error": "The password to log in must be a string"},
                status=views.status.HTTP_400_BAD_REQUEST)

        user = authenticate(
            cast(HttpRequest, request), email=email, password=password)
        if user is None:
            return Response(
                {"error": INVALID_LOGIN_CREDENTIALS},
                status=views.status.HTTP_400_BAD_REQUEST)

        request.session.flush()
        request.session.save()

        login(cast(HttpRequest, request), user)

        umodel = User.objects.get(email=email)

        return Response(
            {"email": umodel.email,
             "isAdmin": umodel.is_superuser},
            status=views.status.HTTP_200_OK)


class Registration(views.APIView):
    """Registration related view."""
    parser_classes: ClassVar = [JSONParser]
    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    throttle_classes: ClassVar = [RegisterRateThrottle]

    def post(self, request: Request) -> Response:
        """Register a new user."""
        if not isinstance(request.data, dict):
            return non_object_body_response()
        if "email" not in request.data:
            return Response(
                {"error": "An email is required to register"},
                status=views.status.HTTP_400_BAD_REQUEST)
        if "password" not in request.data:
            return Response(
                {"error": "A password is required to register"},
                status=views.status.HTTP_400_BAD_REQUEST)

        email = request.data["email"]
        password = request.data["password"]
        if not isinstance(email, str):
            return Response(
                {"error": "The email to register must be a string"},
                status=views.status.HTTP_400_BAD_REQUEST)
        if not isinstance(password, str):
            return Response(
                {"error": "The password to register must be a string"},
                status=views.status.HTTP_400_BAD_REQUEST)

        email_error = account_email_error(email)
        if email_error is not None:
            return Response(
                {"error": email_error},
                status=views.status.HTTP_400_BAD_REQUEST)

        if User.objects.filter(email=email).exists():
            return Response(
                {"error": EMAIL_ALREADY_IN_USE},
                status=views.status.HTTP_400_BAD_REQUEST)

        user = User.objects.create_user(
            email,
            email,
            password,
            is_active=settings.USERS_ACTIVATED_BY_DEFAULT,
        )
        user.save()
        try:
            verify_user(user)
        except Exception:  # pylint: disable=broad-exception-caught
            # Swallowing is the point: the user row is already committed
            # and the account is usable, so a mail outage must not answer
            # a completed registration with a 500 the caller can only
            # retry into "This email is already in use".
            logger.exception("failed to create or send the confirmation mail")
        return Response(status=views.status.HTTP_200_OK)


class ConfirmAccount(HtmlThrottledAPIView):  # USE
    """View for confirming a new account from its emailed code."""
    throttle_classes: ClassVar = [AccountConfirmRateThrottle]
    verification_code_model: type[BaseVerificationCode] = \
        AccountConfirmationCode
    code_type = "confirmation"

    def get(self, request: Request) -> HttpResponse:
        """Render the password reset form."""

        verif_code, msg = \
            check_request_verification_path(
                request.GET.get("code"),
                request,
                self.code_type,
                self.verification_code_model,
            )

        if msg is not None and verif_code is not None:
            verif_code.delete()

        activated = False
        if verif_code is not None:
            user: User = verif_code.user
            verif_code.delete()
            user.activate()
            activated = True

        redirect_uri = (
            f"{settings.EMAIL_REDIRECT_ENDPOINT}"
            f"/login?activation_successful={activated}"
        )
        return HttpResponseRedirect(redirect_uri)


class ForgotPassword(HtmlThrottledAPIView, FirstRefusalThrottledAPIView):
    """View for forgotten password."""

    authentication_classes: ClassVar = [WebAnnotationAuthentication]
    # Dual-keyed like login, and for the same reason -- except that here every
    # served request also sends a mail, so the per-IP bucket is the tightest
    # of the five (gain#694). Per-IP first, and the check stops there: an
    # hourly per-address bucket charged by refused requests would lock a
    # mailbox out of the reset for the rest of the hour.
    throttle_classes: ClassVar = [
        PasswordResetRateThrottle, PasswordResetIdentifierRateThrottle,
    ]

    throttled_template = "forgotten-password.html"

    def get_throttled_context(self, wait: float | None) -> dict[str, Any]:
        """Re-render this page's own form alongside the refusal."""
        return {
            "form": PasswordForgottenForm(),
            "message": throttled_message(wait),
            "message_type": "warn",
            "show_form": True,
        }

    def get(self, request: Request) -> HttpResponse:
        form = PasswordForgottenForm()

        return render(
            cast(HttpRequest, request),
            "forgotten-password.html",
            {"form": form, "show_form": True},
        )

    def post(self, request: Request) -> HttpResponse:
        """Send a reset password email to the user."""
        data = request.data
        if not isinstance(data, Mapping):
            refusal: HttpResponse = non_object_body_response()
            return refusal
        form = PasswordForgottenForm(data)
        is_valid = form.is_valid()
        if not is_valid:
            return render(
                cast(HttpRequest, request),
                "forgotten-password.html",
                {
                    "form": form,
                    "message": "Invalid email",
                    "message_type": "warn",
                    "show_form": True,
                },
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        email = form.cleaned_data["email"]
        message = RESET_LINK_EMAIL_SENT.format(email=email)

        # The response must not depend on whether the address is
        # registered - a differing status or message would let an
        # anonymous caller enumerate the user base. Only the mail
        # is conditional.
        user = User.objects.filter(email=email).first()
        if user is not None:
            try:
                reset_password(user)
            except Exception:  # pylint: disable=broad-exception-caught
                # Swallowing is the point: a mail outage must not
                # produce a 500 here while unregistered addresses get
                # 200 - that difference is the enumeration oracle.
                logger.exception("failed to create or send the reset mail")

        return render(
            cast(HttpRequest, request),
            "forgotten-password.html",
            {
                "form": form,
                "message": message,
                "message_type": "success",
                "show_form": False,
            },
        )


class PasswordReset(HtmlThrottledAPIView):
    """Reset password view."""

    # Shares the confirm_account bucket on purpose: same activity (redeeming
    # a single-use code from a mail), same code space (gain#694).
    throttle_classes: ClassVar = [AccountConfirmRateThrottle]

    verification_code_model: type[BaseVerificationCode] = ResetPasswordCode

    template = "reset-password.html"
    throttled_template = template
    form: type[ResetPasswordForm] = ResetPasswordForm
    code_type = "reset"

    def get(self, request: Request) -> HttpResponse:
        """Render the password reset form."""

        verif_code, msg = \
            check_request_verification_path(
                request.GET.get("code"),
                request,
                self.code_type,
                self.verification_code_model,
            )

        if msg is not None:
            if verif_code is not None:
                verif_code.delete()
            assert self.template is not None
            return render(
                _http_request(request),
                self.template,
                {"message": msg},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        assert verif_code is not None
        user = verif_code.user

        form = self.form(user)
        request.session[f"{self.code_type}_code"] = verif_code.path
        assert self.template is not None
        return render(
            _http_request(request),
            self.template,
            {"form": form},
        )

    def post(self, request: Request) -> HttpResponse:
        """Handle the password reset form."""
        assert isinstance(request.POST, QueryDict)
        verif_code, msg = \
            check_request_verification_path(
                request.POST.get("code"),
                request,
                self.code_type,
                self.verification_code_model,
            )
        assert self.template is not None
        if msg is not None:
            if verif_code is not None:
                verif_code.delete()
            return render(
                _http_request(request),
                self.template,
                {"message": msg},
                status=views.status.HTTP_400_BAD_REQUEST,
            )
        assert verif_code is not None
        user: User = verif_code.user
        form = self.form(user, data=request.data)
        is_valid = form.is_valid()
        if not is_valid:
            return render(
                _http_request(request),
                self.template,
                {
                    "form": form,
                },
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        new_password = form.cleaned_data["new_password1"]
        if not user.is_active:
            user.activate()
        else:
            deauthenticate(user)
        user.change_password(new_password)

        if verif_code is not None:
            verif_code.delete()

        redirect_uri = settings.EMAIL_REDIRECT_ENDPOINT
        return HttpResponseRedirect(f"{redirect_uri}/login")


class AboutPage(views.APIView):
    """View for the about page."""

    def get(self, _: Request) -> Response:
        """Return the about page content."""
        about_path = pathlib.Path(__file__).parent / "about.md"
        about = about_path.read_text().strip()
        return Response(
            about,
            content_type="text/markdown",
            status=views.status.HTTP_200_OK,
        )


class Version(views.APIView):
    """View that returns the gain-core package version."""

    def get(self, _: Request) -> Response:
        """Return the gain-core version string."""
        return Response(
            {"version": version("gain-core")},
            status=views.status.HTTP_200_OK,
        )


# One visible character for each control character and line separator, so
# that client text cannot forge a log line or drive a terminal, and does not
# grow over the limit of a Zulip message.
_VISIBLE_CONTROLS = {
    **{code: 0x2400 + code for code in range(0x20)},
    0x7F: 0x2421,
    **dict.fromkeys((*range(0x80, 0xA0), 0x2028, 0x2029), 0xFFFD),
}
_VISIBLE_STACK_CONTROLS = {
    code: visible for code, visible in _VISIBLE_CONTROLS.items()
    if code not in {ord("\t"), ord("\n")}
}


def _loggable_client_text(text: str) -> str:
    """Return ``text`` with no url credentials and no backtick fence.

    A run of three or more backticks can close the fence that
    ``ZulipHandler`` puts around a record, and the text after it would
    render as markup.
    """
    return re.sub(r"`{3,}", "'''", strip_url_credentials(text))


def _loggable_client_stack(text: str) -> str:
    """Return a loggable ``text`` that keeps its lines.

    Each line after the first one starts with whitespace, so none looks
    like a record of the log. The indent can push the end of the stack over
    the cap, and that end is cut.
    """
    stack = _loggable_client_text(text).translate(_VISIBLE_STACK_CONTROLS)
    return re.sub(r"\n(?=\S)", "\n  ", stack)[
        :ClientErrorSerializer.MAX_STACK_LENGTH]


class ClientErrors(views.APIView):
    """View that logs an unhandled error of the web UI to Zulip."""

    # ``WebAnnotationAuthentication`` saves a session row for each anonymous
    # request, and a report needs none.
    authentication_classes: ClassVar = [SessionAuthentication]
    parser_classes: ClassVar = [JSONParser]
    throttle_classes: ClassVar = [
        AnonymousClientErrorsRateThrottle,
        UserClientErrorsRateThrottle,
    ]

    MAX_BODY_LENGTH = 64 * 1024

    def post(self, request: Request) -> Response:
        """Log one error report of a browser."""
        # The declared length decides before the body is parsed. A request
        # that declares no length is refused too: it would evade the limit.
        try:
            length = int(request.META.get("CONTENT_LENGTH", ""))
        except ValueError:
            length = None
        if length is None or length > self.MAX_BODY_LENGTH:
            return Response(
                {"error": (
                    f"the request body must declare a length of at most "
                    f"{self.MAX_BODY_LENGTH} bytes"
                )},
                status=views.status.HTTP_400_BAD_REQUEST,
            )

        try:
            data = request.data
        except RecursionError as error:
            # ``JSONParser`` turns only a ``ValueError`` into a 400, and
            # deep nesting fits in the limit of the body.
            raise ParseError("the request body is nested too deep") from error
        serializer = ClientErrorSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        report = {
            field: _loggable_client_text(text).translate(_VISIBLE_CONTROLS)
            for field, text in serializer.validated_data.items()
            if field != "stack"
        }
        # The cut comes after the credentials are gone: a password can
        # hold a ``?`` or a ``#``.
        report["url"] = re.split(r"[?#]", report["url"], maxsplit=1)[0]
        web_ui_logger.error(
            "web_ui error\n"
            "gain-core: %s\n"
            "name: %s\n"
            "message: %s\n"
            "url: %s\n"
            "userAgent: %s\n"
            "stack: %s",
            version("gain-core"),
            report["name"],
            report["message"],
            report["url"],
            report["userAgent"],
            _loggable_client_stack(serializer.validated_data["stack"]),
            extra={"zulip_topic": f"{settings.PUBLIC_NAME} web_ui"},
        )
        return Response(status=views.status.HTTP_204_NO_CONTENT)
