import os
import uuid
from django.utils import timezone
from pymongo import MongoClient

from .models import AccionLogChoices, FuenteIngresoChoices, OutboxLog


def registrar_log(
    *,
    usuario,
    accion: str,
    detalle: str,
    fuente: str = FuenteIngresoChoices.MANUAL,
    calificacion_id: int | None = None,
    corredor_id: int | None = None,
    valor_anterior: dict | None = None,
    valor_nuevo: dict | None = None,
) -> OutboxLog:
    uid = getattr(usuario, 'id', None) or 0
    username = getattr(usuario, 'username', 'anonimo')
    if corredor_id is None and hasattr(usuario, 'perfil') and usuario.perfil.corredor_id:
        corredor_id = usuario.perfil.corredor_id

    evento_uuid = f"nuam-{timezone.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:10]}"
    ahora_iso = timezone.now().isoformat()

    payload = {
        '_id': evento_uuid,
        'calificacion_id': calificacion_id,
        'usuario_id': uid,
        'nombre_usuario': username,
        'corredor_id': corredor_id,
        'accion': accion,
        'entidad': 'calificacion',
        'fecha_hora': ahora_iso,
        'fuente': fuente,
        'detalle': detalle,
        'valor_anterior': valor_anterior,
        'valor_nuevo': valor_nuevo,
    }

    registro = OutboxLog.objects.create(
        evento_uuid=evento_uuid,
        calificacion_id_ref=calificacion_id,
        usuario_id_ref=uid,
        corredor_id_ref=corredor_id,
        accion=accion if accion in AccionLogChoices.values else AccionLogChoices.ACCESO_DENEGADO,
        fuente=fuente,
        payload=payload,
    )

    enviar_evento_mongodb(registro)
    return registro


def enviar_evento_mongodb(registro: OutboxLog) -> bool:
    uri = os.environ.get('MONGO_URI', '').strip()
    if not uri:
        return False
    db_name = os.environ.get('MONGO_DB', 'nuam_auditoria').strip()
    try:
        client = MongoClient(uri, serverSelectionTimeoutMS=2500)
        col = client[db_name]['log_auditoria']
        col.update_one(
            {'_id': registro.evento_uuid},
            {'$setOnInsert': registro.payload},
            upsert=True,
        )
        registro.enviado_en = timezone.now()
        registro.save(update_fields=['enviado_en'])
        client.close()
        return True
    except Exception:
        return False


def sincronizar_outbox_pendiente(limite: int = 100) -> dict[str, int | bool]:
    uri = os.environ.get('MONGO_URI', '').strip()
    pendientes_qs = OutboxLog.objects.filter(enviado_en__isnull=True).order_by('creado_en', 'id')
    lote = list(pendientes_qs[: max(1, int(limite))])
    if not uri:
        return {
            'revisados': len(lote),
            'enviados': 0,
            'pendientes': pendientes_qs.count(),
            'mongo_configurado': False,
        }

    enviados = 0
    for registro in lote:
        if enviar_evento_mongodb(registro):
            enviados += 1

    return {
        'revisados': len(lote),
        'enviados': enviados,
        'pendientes': OutboxLog.objects.filter(enviado_en__isnull=True).count(),
        'mongo_configurado': True,
    }
