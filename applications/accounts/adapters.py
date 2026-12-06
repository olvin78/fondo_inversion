from allauth.account.adapter import DefaultAccountAdapter
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from django.shortcuts import redirect


class ApprovalAccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request):
        return False


class ApprovalSocialAccountAdapter(DefaultSocialAccountAdapter):
    def is_open_for_signup(self, request, sociallogin):
        return False

    def pre_social_login(self, request, sociallogin):
        if sociallogin.is_existing:
            return
        if sociallogin.state.get("process") == "connect" and request.user.is_authenticated:
            return
        raise ImmediateHttpResponse(redirect("account_signup"))
