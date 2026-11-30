from django.core.management.base import BaseCommand, CommandError

from calificaciones.auditoria import sincronizar_outbox_pendiente


class Command(BaseCommand):
    help = 'Reintenta el envio hacia MongoDB Atlas de los eventos pendientes en outbox_log.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--limite',
            type=int,
            default=100,
            help='Cantidad maxima de registros pendientes a procesar en esta ejecucion.',
        )

    def handle(self, *args, **options):
        limite = options['limite']
        if limite < 1:
            raise CommandError('El parametro --limite debe ser mayor o igual a 1.')

        resultado = sincronizar_outbox_pendiente(limite=limite)
        if not resultado['mongo_configurado']:
            self.stdout.write(
                f"MONGO_URI no configurado: {resultado['pendientes']} evento(s) resguardados en outbox_log local."
            )
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"Sincronizacion completada: {resultado['enviados']}/{resultado['revisados']} enviados, "
                f"{resultado['pendientes']} pendientes."
            )
        )
