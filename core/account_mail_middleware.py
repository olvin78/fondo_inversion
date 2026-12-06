from django.shortcuts import render
from django.utils.cache import add_never_cache_headers
from django.utils.deprecation import MiddlewareMixin

from core.services.brevo_mail import MailDeliveryUnavailable


class AccountMailUnavailableMiddleware(MiddlewareMixin):
    def process_exception(self, request, exception):
        if not isinstance(exception, MailDeliveryUnavailable) or not request.path_info.startswith("/accounts/"):
            return None
        response = render(request, "account/mail_unavailable.html", status=503)
        add_never_cache_headers(response)
        return response
