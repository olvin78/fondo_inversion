"""Decoradores compartidos del proyecto."""
from django.contrib.admin.views.decorators import staff_member_required

# El admin de Django puede estar deshabilitado en produccion. El decorador
# original redirige a "admin:login" y provoca un 500 si esa ruta no existe;
# aqui se manda siempre al login normal de la web.
staff_required = staff_member_required(login_url="account_login")
