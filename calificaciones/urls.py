from django.urls import path

from . import views

urlpatterns = [
    path('', views.raiz_redirect, name='raiz'),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('mantenedor/', views.mantenedor_view, name='mantenedor'),
    path('calificaciones/nueva/', views.ingresar_paso1_view, name='ingresar_paso1'),
    path('calificaciones/nueva/montos/', views.ingresar_paso2_montos_view, name='ingresar_paso2'),
    path('calificaciones/nueva/factores/', views.ingresar_paso3_factores_view, name='ingresar_paso3'),
    path('calificaciones/nueva/cancelar/', views.cancelar_ingreso_view, name='cancelar_ingreso'),
    path('calificaciones/<int:id_calificacion>/', views.detalle_calificacion_view, name='detalle_calificacion'),
    path('calificaciones/<int:id_calificacion>/modificar/', views.modificar_paso1_view, name='modificar_paso1'),
    path('calificaciones/<int:id_calificacion>/modificar/montos/', views.modificar_paso2_montos_view, name='modificar_paso2'),
    path('calificaciones/<int:id_calificacion>/modificar/factores/', views.modificar_paso3_factores_view, name='modificar_paso3'),
    path('calificaciones/<int:id_calificacion>/eliminar/', views.eliminar_calificacion_view, name='eliminar_calificacion'),
    path('carga-masiva/', views.carga_masiva_view, name='carga_masiva'),
    path('carga-masiva/<int:id_carga>/confirmar/', views.confirmar_carga_masiva_view, name='confirmar_carga_masiva'),
    path('carga-masiva/ejemplo.csv', views.descargar_ejemplo_csv_view, name='descargar_ejemplo_csv'),
    path('auditoria/', views.auditoria_view, name='auditoria'),
    path('usuarios/', views.usuarios_roles_view, name='usuarios_roles'),
    path('usuarios/<int:perfil_id>/desbloquear/', views.desbloquear_usuario_view, name='desbloquear_usuario'),
]
