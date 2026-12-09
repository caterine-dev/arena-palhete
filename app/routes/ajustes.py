from datetime import datetime
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from app.models import db, Configuracao, PlanoMensalista
from app.services.disponibilidade import (
    DEFAULT_SEMANA_ABERTURA,
    DEFAULT_SEMANA_FECHAMENTO,
    DEFAULT_FDS_ABERTURA,
    DEFAULT_FDS_FECHAMENTO,
    parse_hora_str_minutos,
)
from app.services.google_calendar import DEFAULT_CALENDAR_REF, invalidar_cache_dia
from app.services.google_sheets import extrair_spreadsheet_id, sincronizar_tudo_planilha
from app.services.mensalidades import DEFAULT_DIA_VENCIMENTO, obter_dia_vencimento

ajustes_bp = Blueprint('ajustes', __name__, url_prefix='/ajustes')


def _parse_valor_positivo(valor_str):
    valor = float(valor_str.strip().replace(',', '.'))
    if valor < 0:
        raise ValueError('Valor negativo')
    return valor


def _validar_hhmm(valor_str):
    dt = datetime.strptime(valor_str.strip(), '%H:%M')
    return dt.strftime('%H:%M')


@ajustes_bp.route('/', methods=['GET', 'POST'])
@login_required
def index():
    if not current_user.is_gerente():
        flash('Acesso restrito para Gerentes.', 'error')
        return redirect(url_for('agenda.index'))

    if request.method == 'POST':
        try:
            # 1. Valida e salva os horários (Segunda a Sexta e Sábado/Domingo)
            sem_ab = _validar_hhmm(request.form.get('semana_abertura', DEFAULT_SEMANA_ABERTURA))
            sem_fe = _validar_hhmm(request.form.get('semana_fechamento', DEFAULT_SEMANA_FECHAMENTO))
            fds_ab = _validar_hhmm(request.form.get('fds_abertura', DEFAULT_FDS_ABERTURA))
            fds_fe = _validar_hhmm(request.form.get('fds_fechamento', DEFAULT_FDS_FECHAMENTO))

            sem_ab_min, _ = parse_hora_str_minutos(sem_ab, DEFAULT_SEMANA_ABERTURA, is_fechamento=False)
            sem_fe_min, _ = parse_hora_str_minutos(sem_fe, DEFAULT_SEMANA_FECHAMENTO, is_fechamento=True)
            fds_ab_min, _ = parse_hora_str_minutos(fds_ab, DEFAULT_FDS_ABERTURA, is_fechamento=False)
            fds_fe_min, _ = parse_hora_str_minutos(fds_fe, DEFAULT_FDS_FECHAMENTO, is_fechamento=True)

            if sem_fe_min <= sem_ab_min or fds_fe_min <= fds_ab_min:
                flash('O horário de fechamento deve ser posterior ao horário de abertura.', 'error')
                return redirect(url_for('ajustes.index'))

            Configuracao.set('semana_abertura', sem_ab, 'Abertura Segunda a Sexta')
            Configuracao.set('semana_fechamento', sem_fe, 'Fechamento Segunda a Sexta')
            Configuracao.set('fds_abertura', fds_ab, 'Abertura Sábado e Domingo')
            Configuracao.set('fds_fechamento', fds_fe, 'Fechamento Sábado e Domingo')

            # Mantém chaves legadas atualizadas para compatibilidade
            Configuracao.set('hora_abertura', str(int(sem_ab.split(':')[0])), 'Horário de abertura da Arena')
            Configuracao.set('hora_fechamento', str(int(sem_fe.split(':')[0])), 'Horário de fechamento da Arena')

            # 2. Agenda do Google Calendar (nome ou ID) e Planilha Google (link ou ID)
            gcal_id = request.form.get('google_calendar_id', '').strip() or DEFAULT_CALENDAR_REF
            Configuracao.set('google_calendar_id', gcal_id, 'Nome ou ID da agenda no Google Calendar')
            invalidar_cache_dia(None)

            gsheet_raw = request.form.get('google_sheet_id', '').strip()
            gsheet_id = extrair_spreadsheet_id(gsheet_raw)
            Configuracao.set('google_sheet_id', gsheet_id, 'ID da Planilha Google de Controle Financeiro')

            # 3. Valida e salva os preços avulsos (1h, 1h30, 2h)
            for chave, campo, desc in [
                ('valor_avulso_1h', 'valor_avulso_1h', 'Valor Avulso 1h'),
                ('valor_avulso_1h30', 'valor_avulso_1h30', 'Valor Avulso 1h30'),
                ('valor_avulso_2h', 'valor_avulso_2h', 'Valor Avulso 2h'),
            ]:
                val_str = request.form.get(campo, '').strip()
                if val_str:
                    val = _parse_valor_positivo(val_str)
                    Configuracao.set(chave, f'{val:.2f}', desc)

            # 4. Valida e salva os preços dos mensalistas e dia limite de pagamento
            dia_venc_str = request.form.get('dia_vencimento_mensalista', str(DEFAULT_DIA_VENCIMENTO)).strip()
            if dia_venc_str:
                dia_venc = int(dia_venc_str)
                if not (1 <= dia_venc <= 28):
                    flash('O dia limite de pagamento dos mensalistas deve ser entre 1 e 28.', 'error')
                    return redirect(url_for('ajustes.index'))
                Configuracao.set('dia_vencimento_mensalista', str(dia_venc), 'Dia limite de pagamento mensal')

            for nome in ['1h', '1h30', '2h']:
                valor_str = request.form.get(f'valor_mensal_{nome}', '').strip()
                if valor_str:
                    val = _parse_valor_positivo(valor_str)
                    plano = PlanoMensalista.query.filter_by(nome=nome).first()
                    if plano:
                        plano.valor_mensal = val

            db.session.commit()
            flash('Configurações do sistema atualizadas!', 'success')
        except ValueError:
            db.session.rollback()
            flash('Verifique os horários e valores informados.', 'error')

        return redirect(url_for('ajustes.index'))

    valor_legado = Configuracao.get('valor_avulso_hora', '150.00')
    configs = {
        'semana_abertura': Configuracao.get('semana_abertura', DEFAULT_SEMANA_ABERTURA),
        'semana_fechamento': Configuracao.get('semana_fechamento', DEFAULT_SEMANA_FECHAMENTO),
        'fds_abertura': Configuracao.get('fds_abertura', DEFAULT_FDS_ABERTURA),
        'fds_fechamento': Configuracao.get('fds_fechamento', DEFAULT_FDS_FECHAMENTO),
        'google_calendar_id': Configuracao.get('google_calendar_id', DEFAULT_CALENDAR_REF),
        'google_sheet_id': Configuracao.get('google_sheet_id', ''),
        'dia_vencimento_mensalista': obter_dia_vencimento(),
        'valor_avulso_1h': Configuracao.get('valor_avulso_1h', valor_legado),
        'valor_avulso_1h30': Configuracao.get('valor_avulso_1h30', '200.00'),
        'valor_avulso_2h': Configuracao.get('valor_avulso_2h', '250.00'),
    }

    planos_db = PlanoMensalista.query.all()
    planos = {p.nome: p.valor_mensal for p in planos_db}

    return render_template('ajustes/index.html', configs=configs, planos=planos)


@ajustes_bp.route('/sincronizar-planilha', methods=['POST'])
@login_required
def sincronizar_planilha():
    if not current_user.is_gerente():
        flash('Acesso restrito para Gerentes.', 'error')
        return redirect(url_for('agenda.index'))

    ok, msg = sincronizar_tudo_planilha(usuario_nome=current_user.nome)
    flash(msg, 'success' if ok else 'error')
    return redirect(url_for('ajustes.index'))
