import os
import time as time_mod
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from flask import has_app_context
from google.oauth2 import service_account
from googleapiclient.discovery import build

# Escopo de permissão para ler e escrever na agenda
SCOPES = ['https://www.googleapis.com/auth/calendar']

# Nome padrão da agenda secundária no Google Calendar (pode ser sobrescrito em Ajustes ou .env)
DEFAULT_CALENDAR_REF = 'RESERVAS ARENA'
FALLBACK_PRIMARY_CALENDAR = 'arenapalhete@gmail.com'

# Fuso horário de Brasília (UTC-03:00)
BRT_TZ = timezone(timedelta(hours=-3))

# Cache simples em memória: { 'YYYY-MM-DD': (timestamp, eventos, status, mensagem) }
_EVENTOS_CACHE = {}
_RESOLVED_CALENDAR_CACHE = {}  # { ref_str: (timestamp, calendar_id, calendar_name) }
CACHE_TTL_SECONDS = 30
CALENDAR_LIST_TTL_SECONDS = 300


def get_configured_calendar_ref():
    """Retorna o nome ou ID da agenda configurado em Ajustes, .env ou padrão ('RESERVAS ARENA')."""
    if has_app_context():
        try:
            from app.models import Configuracao
            val = Configuracao.get('google_calendar_id')
            if val and val.strip():
                return val.strip()
        except Exception:
            pass
    env_val = os.environ.get('GOOGLE_CALENDAR_ID', '').strip()
    return env_val or DEFAULT_CALENDAR_REF


def get_credentials_path():
    custom_path = os.environ.get('GOOGLE_CREDENTIALS_PATH', '').strip()
    if custom_path:
        return custom_path
    return os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        'credenciais_google.json',
    )


def invalidar_cache_dia(data_ref=None):
    """Remove uma data específica (ou todo o cache) após alterações na agenda."""
    if data_ref is None:
        _EVENTOS_CACHE.clear()
        _RESOLVED_CALENDAR_CACHE.clear()
        return
    chave = data_ref.isoformat() if isinstance(data_ref, (date, datetime)) else str(data_ref)
    _EVENTOS_CACHE.pop(chave, None)


def get_calendar_service():
    """Lê o arquivo JSON com a chave de conta de serviço e conecta no Google Calendar."""
    key_path = get_credentials_path()
    if not os.path.exists(key_path):
        return None

    creds = service_account.Credentials.from_service_account_file(key_path, scopes=SCOPES)
    return build('calendar', 'v3', credentials=creds, cache_discovery=False)


def resolve_calendar_id(service, force_refresh=False):
    """
    Resolve a referência configurada (nome da agenda, ex: 'RESERVAS ARENA', ou ID '@group.calendar.google.com').
    Retorna (calendar_id, calendar_label).
    """
    ref = get_configured_calendar_ref()

    # Se já parece um ID/email de calendário, usa direto
    if '@' in ref or ref.lower() == 'primary':
        return ref, ref

    agora = time_mod.monotonic()
    if not force_refresh and ref in _RESOLVED_CALENDAR_CACHE:
        ts, cid, cname = _RESOLVED_CALENDAR_CACHE[ref]
        if (agora - ts) < CALENDAR_LIST_TTL_SECONDS:
            return cid, cname

    try:
        lista = service.calendarList().list().execute().get('items', [])
        alvo_lower = ref.lower()
        for item in lista:
            summary = (item.get('summary') or '').strip()
            if summary.lower() == alvo_lower or alvo_lower in summary.lower():
                cid = item['id']
                _RESOLVED_CALENDAR_CACHE[ref] = (agora, cid, summary)
                return cid, summary
    except Exception as e:
        print(f"Aviso ao listar agendas da conta de serviço: {e}")

    # Fallback para o e-mail principal caso a agenda secundária não apareça em calendarList
    return FALLBACK_PRIMARY_CALENDAR, f"{FALLBACK_PRIMARY_CALENDAR} (agenda '{ref}' não localizada)"


def _parse_iso_to_brt(iso_str):
    if iso_str.endswith('Z'):
        iso_str = iso_str[:-1] + '+00:00'
    dt = datetime.fromisoformat(iso_str)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=BRT_TZ)
    return dt.astimezone(BRT_TZ)


def _extrair_eventos_para_dia(itens, data_alvo):
    """Filtra e recorta a lista de eventos brutos da API do Google para um dia específico."""
    inicio_dia = datetime.combine(data_alvo, time(0, 0, 0), tzinfo=BRT_TZ)
    fim_dia = datetime.combine(data_alvo, time(23, 59, 59), tzinfo=BRT_TZ)
    eventos = []

    for ev in itens:
        if ev.get('status') == 'cancelled':
            continue

        start_info = ev.get('start', {})
        end_info = ev.get('end', {})
        titulo = (ev.get('summary') or 'Horário Ocupado (Google Agenda)').strip()
        descricao = (ev.get('description') or '').strip()

        if 'dateTime' in start_info and 'dateTime' in end_info:
            dt_ini = _parse_iso_to_brt(start_info['dateTime'])
            dt_fim = _parse_iso_to_brt(end_info['dateTime'])

            if dt_fim <= inicio_dia or dt_ini >= (fim_dia + timedelta(seconds=1)):
                continue

            if dt_ini < inicio_dia:
                inicio_min = 0
                h_ini = time(0, 0)
            else:
                inicio_min = dt_ini.hour * 60 + dt_ini.minute
                h_ini = dt_ini.time().replace(second=0, microsecond=0)

            if dt_fim > fim_dia:
                fim_min = 24 * 60
                h_fim = time(23, 59)
            else:
                fim_min = dt_fim.hour * 60 + dt_fim.minute
                h_fim = dt_fim.time().replace(second=0, microsecond=0)

            if fim_min <= inicio_min:
                continue

            eventos.append({
                'id': ev.get('id'),
                'titulo': titulo,
                'descricao': descricao,
                'hora_inicio': h_ini,
                'hora_fim': h_fim,
                'inicio_min': inicio_min,
                'fim_min': fim_min,
                'dia_inteiro': False,
                'origem': 'google_calendar',
            })
        elif 'date' in start_info:
            d_ini = date.fromisoformat(start_info['date'])
            d_fim = date.fromisoformat(end_info.get('date', start_info['date']))
            if d_ini <= data_alvo < d_fim or (d_ini == data_alvo == d_fim):
                eventos.append({
                    'id': ev.get('id'),
                    'titulo': titulo,
                    'descricao': descricao,
                    'hora_inicio': time(0, 0),
                    'hora_fim': time(23, 59),
                    'inicio_min': 0,
                    'fim_min': 24 * 60,
                    'dia_inteiro': True,
                    'origem': 'google_calendar',
                })

    eventos.sort(key=lambda e: (e['inicio_min'], e['fim_min']))
    return eventos


def listar_eventos_periodo(data_inicio, data_fim, force_refresh=False):
    """
    Busca todos os eventos de um intervalo de datas em UMA ÚNICA chamada à API do Google
    e popula o cache diário automaticamente.

    Retorna: (eventos_por_data: dict[date, list], status: str, mensagem: str)
    """
    if isinstance(data_inicio, datetime):
        data_inicio = data_inicio.date()
    if isinstance(data_fim, datetime):
        data_fim = data_fim.date()

    dias = []
    d = data_inicio
    while d <= data_fim:
        dias.append(d)
        d += timedelta(days=1)

    agora = time_mod.monotonic()

    # Se todos os dias já estiverem em cache válido, evita chamada HTTP
    if not force_refresh and dias:
        todos_em_cache = True
        por_data_cache = {}
        status_final = 'conectado'
        msg_final = ''
        for dia in dias:
            chave = dia.isoformat()
            if chave in _EVENTOS_CACHE and (agora - _EVENTOS_CACHE[chave][0]) < CACHE_TTL_SECONDS:
                _, evs_c, st_c, msg_c = _EVENTOS_CACHE[chave]
                por_data_cache[dia] = evs_c
                status_final = st_c
                msg_final = msg_c
            else:
                todos_em_cache = False
                break
        if todos_em_cache:
            return por_data_cache, status_final, msg_final

    key_path = get_credentials_path()
    if not os.path.exists(key_path):
        msg = (
            'Arquivo credenciais_google.json não encontrado na raiz do projeto. '
            'Exibindo apenas reservas locais.'
        )
        return {dia: [] for dia in dias}, 'sem_credenciais', msg

    try:
        service = get_calendar_service()
        if not service:
            return {dia: [] for dia in dias}, 'sem_credenciais', 'Credenciais do Google Agenda indisponíveis.'

        calendar_id, calendar_label = resolve_calendar_id(service, force_refresh=force_refresh)

        dt_min = datetime.combine(data_inicio, time(0, 0, 0), tzinfo=BRT_TZ)
        dt_max = datetime.combine(data_fim, time(23, 59, 59), tzinfo=BRT_TZ)

        resposta = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=dt_min.isoformat(),
                timeMax=dt_max.isoformat(),
                singleEvents=True,
                orderBy='startTime',
                maxResults=500,
            )
            .execute()
        )

        itens = resposta.get('items', [])
        msg_ok = f'Google Agenda ({calendar_label})'
        por_data = {}

        for dia in dias:
            evs_dia = _extrair_eventos_para_dia(itens, dia)
            por_data[dia] = evs_dia
            _EVENTOS_CACHE[dia.isoformat()] = (agora, evs_dia, 'conectado', msg_ok)

        return por_data, 'conectado', msg_ok

    except Exception as e:
        print(f"Erro ao consultar eventos do período no Google Calendar: {e}")
        return {dia: [] for dia in dias}, 'erro', f'Não foi possível consultar o Google Agenda ({e}).'


def listar_eventos_dia(data_alvo, force_refresh=False):
    """
    Busca todos os eventos cadastrados no Google Agenda para `data_alvo`.

    Retorna uma tupla: (eventos, status, mensagem)
      - status: 'conectado' | 'sem_credenciais' | 'erro'
    """
    if isinstance(data_alvo, datetime):
        data_alvo = data_alvo.date()

    por_data, status, mensagem = listar_eventos_periodo(data_alvo, data_alvo, force_refresh=force_refresh)
    return por_data.get(data_alvo, []), status, mensagem


def verificar_conflito_google(data_alvo, hora_inicio, hora_fim):
    """Retorna o primeiro evento conflitante no Google Agenda, ou None se estiver livre."""
    eventos, status, _ = listar_eventos_dia(data_alvo)
    if status != 'conectado' or not eventos:
        return None

    ini_min = hora_inicio.hour * 60 + hora_inicio.minute
    fim_min = hora_fim.hour * 60 + hora_fim.minute
    if fim_min <= ini_min:
        fim_min += 24 * 60

    for ev in eventos:
        if ev['inicio_min'] < fim_min and ev['fim_min'] > ini_min:
            return ev
    return None


def criar_evento(reserva, cliente_nome):
    """Cria o bloco na agenda do Google para a reserva informada."""
    try:
        service = get_calendar_service()
    except Exception as e:
        print(f"Erro ao autenticar no Google Calendar: {e}")
        return None

    if not service:
        return None

    try:
        calendar_id, _ = resolve_calendar_id(service)

        data_inicio = reserva.data
        data_fim = reserva.data
        if reserva.hora_fim <= reserva.hora_inicio:
            data_fim = reserva.data + timedelta(days=1)

        inicio_iso = f"{data_inicio.isoformat()}T{reserva.hora_inicio.strftime('%H:%M:%S')}-03:00"
        fim_iso = f"{data_fim.isoformat()}T{reserva.hora_fim.strftime('%H:%M:%S')}-03:00"

        evento = {
            'summary': f'Arena: {cliente_nome}',
            'description': (
                f'Reserva #{reserva.id}\n'
                f'Tipo: {reserva.tipo.upper()}\n'
                f'Status: {reserva.status.upper()}'
            ),
            'start': {'dateTime': inicio_iso, 'timeZone': 'America/Sao_Paulo'},
            'end': {'dateTime': fim_iso, 'timeZone': 'America/Sao_Paulo'},
            'colorId': '11',
        }

        evento_criado = service.events().insert(calendarId=calendar_id, body=evento).execute()
        invalidar_cache_dia(reserva.data)
        return evento_criado.get('id')

    except Exception as e:
        print(f"Erro ao criar evento no Google Calendar: {e}")
        return None


def _normalizar_texto(texto):
    txt = unicodedata.normalize('NFKD', str(texto or '')).encode('ascii', 'ignore').decode('ascii')
    return ' '.join(txt.lower().split())


def _nomes_compativeis(nome_cliente, titulo_evento):
    n_cli = _normalizar_texto(nome_cliente)
    t_ev = _normalizar_texto(titulo_evento)
    if not n_cli or not t_ev:
        return False
    if n_cli in t_ev or t_ev in n_cli:
        return True
    # Compara palavras relevantes (>= 3 letras, ignorando prefixos genéricos)
    ignorar = {'arena', 'reservado', 'para', 'grupo', 'mensalista', 'quinzenalista', 'fixo', 'quadra'}
    palavras_cli = [p for p in n_cli.replace('-', ' ').split() if len(p) >= 3 and p not in ignorar]
    palavras_ev = set(p for p in t_ev.replace('-', ' ').split() if len(p) >= 3 and p not in ignorar)
    return bool(palavras_cli) and any(p in palavras_ev for p in palavras_cli)


def criar_evento_recorrente(contrato, cliente_nome, primeira_data):
    """
    Cria UM ÚNICO evento recorrente no Google Calendar (sem data fim, repetição semanal
    ou quinzenal via RRULE). Antes de criar, verifica se já existe evento no mesmo horário
    para NÃO duplicar mensalistas antigos que já estão no Google Agenda.
    Retorna: event_id | 'ja_existente' | None
    """
    try:
        service = get_calendar_service()
    except Exception as e:
        print(f"Erro ao autenticar no Google Calendar (recorrente): {e}")
        return None

    if not service:
        return None

    try:
        calendar_id, _ = resolve_calendar_id(service)

        # Verifica se já existe evento no mesmo dia e horário (evita duplicar mensalistas já no Google Agenda)
        c_ini = contrato.hora_inicio.hour * 60 + contrato.hora_inicio.minute
        c_fim = contrato.hora_fim.hour * 60 + contrato.hora_fim.minute
        if c_fim <= c_ini:
            c_fim += 24 * 60

        eventos_dia, status_ev, _ = listar_eventos_dia(primeira_data, force_refresh=True)
        if status_ev == 'conectado':
            for ev in eventos_dia:
                mesmo_horario = (ev['inicio_min'] == c_ini and ev['fim_min'] == c_fim)
                if mesmo_horario:
                    return 'ja_existente'

        data_fim_bloco = primeira_data
        if contrato.hora_fim <= contrato.hora_inicio:
            data_fim_bloco = primeira_data + timedelta(days=1)

        inicio_iso = f"{primeira_data.isoformat()}T{contrato.hora_inicio.strftime('%H:%M:%S')}-03:00"
        fim_iso = f"{data_fim_bloco.isoformat()}T{contrato.hora_fim.strftime('%H:%M:%S')}-03:00"

        intervalo = 2 if contrato.frequencia == 'quinzenalista' else 1
        rrule = f"RRULE:FREQ=WEEKLY;INTERVAL={intervalo}"
        if contrato.data_fim:
            rrule += f";UNTIL={contrato.data_fim.strftime('%Y%m%d')}T235959Z"

        freq_label = (contrato.frequencia or 'mensalista').upper()
        evento = {
            'summary': f'Arena: {cliente_nome}',
            'description': (
                f'Contrato #{contrato.id}\n'
                f'Tipo: {freq_label}\n'
                f'Status: ATIVO'
            ),
            'start': {'dateTime': inicio_iso, 'timeZone': 'America/Sao_Paulo'},
            'end': {'dateTime': fim_iso, 'timeZone': 'America/Sao_Paulo'},
            'recurrence': [rrule],
            'colorId': '11',
        }

        evento_criado = service.events().insert(calendarId=calendar_id, body=evento).execute()
        invalidar_cache_dia(None)
        return evento_criado.get('id')
    except Exception as e:
        print(f"Erro ao criar evento recorrente no Google Calendar: {e}")
        return None


def encerrar_evento_recorrente(contrato, cliente_nome, a_partir_de=None):
    """
    Encerra ou remove do Google Calendar a série recorrente de um contrato mensalista
    (ou eventos avulsos criados pelo padrão antigo), em no máximo 2 chamadas HTTP.
    """
    try:
        service = get_calendar_service()
    except Exception as e:
        print(f"Erro ao autenticar no Google Calendar (encerrar recorrente): {e}")
        return False

    if not service:
        return False

    try:
        calendar_id, _ = resolve_calendar_id(service)
        hoje = a_partir_de or date.today()
        dt_min = datetime.combine(hoje, time(0, 0, 0), tzinfo=BRT_TZ)
        dt_max = datetime.combine(hoje + timedelta(days=30), time(23, 59, 59), tzinfo=BRT_TZ)

        resposta = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=dt_min.isoformat(),
                timeMax=dt_max.isoformat(),
                singleEvents=False,
                q=cliente_nome,
                maxResults=50,
            )
            .execute()
        )

        marcador_contrato = f'contrato #{contrato.id}'
        titulo_esperado = f'arena: {cliente_nome}'.lower()
        alterou = False

        for ev in resposta.get('items', []):
            if ev.get('status') == 'cancelled':
                continue
            desc = (ev.get('description') or '').lower()
            titulo = (ev.get('summary') or '').lower()

            eh_mesmo = (marcador_contrato in desc) or (
                titulo == titulo_esperado and ev.get('recurrence')
            )
            if not eh_mesmo or not ev.get('id'):
                continue

            if ev.get('recurrence'):
                # Se a série começou antes de hoje, encerra ontem via UNTIL para preservar histórico passado
                start_dt_str = ev.get('start', {}).get('dateTime')
                data_inicio_serie = None
                if start_dt_str:
                    try:
                        data_inicio_serie = _parse_iso_to_brt(start_dt_str).date()
                    except Exception:
                        data_inicio_serie = None

                if data_inicio_serie and data_inicio_serie < hoje:
                    ontem = hoje - timedelta(days=1)
                    novas_regras = []
                    for regra in ev['recurrence']:
                        if regra.upper().startswith('RRULE:'):
                            partes = [p for p in regra.split(';') if not p.upper().startswith(('UNTIL=', 'COUNT='))]
                            partes.append(f"UNTIL={ontem.strftime('%Y%m%d')}T235959Z")
                            novas_regras.append(';'.join(partes))
                        else:
                            novas_regras.append(regra)
                    ev['recurrence'] = novas_regras
                    service.events().patch(
                        calendarId=calendar_id,
                        eventId=ev['id'],
                        body={'recurrence': novas_regras},
                    ).execute()
                else:
                    service.events().delete(calendarId=calendar_id, eventId=ev['id']).execute()
                alterou = True
            else:
                service.events().delete(calendarId=calendar_id, eventId=ev['id']).execute()
                alterou = True

        if alterou:
            invalidar_cache_dia(None)
        return alterou
    except Exception as e:
        print(f"Erro ao encerrar evento recorrente no Google Calendar: {e}")
        return False


def remover_evento_por_reserva(reserva, cliente_nome):
    """Remove do Google Calendar o evento correspondente a uma reserva cancelada."""
    try:
        service = get_calendar_service()
    except Exception as e:
        print(f"Erro ao autenticar no Google Calendar para exclusão: {e}")
        return False

    if not service:
        return False

    try:
        calendar_id, _ = resolve_calendar_id(service)
        eventos, status, _ = listar_eventos_dia(reserva.data, force_refresh=True)
        if status != 'conectado':
            return False

        ini_min = reserva.hora_inicio.hour * 60 + reserva.hora_inicio.minute
        fim_min = reserva.hora_fim.hour * 60 + reserva.hora_fim.minute
        if fim_min <= ini_min:
            fim_min = 24 * 60

        titulo_esperado = f'Arena: {cliente_nome}'.lower()
        marcador_id = f'reserva #{reserva.id}'

        for ev in eventos:
            titulo_ev = (ev.get('titulo') or '').lower()
            desc_ev = (ev.get('descricao') or '').lower()
            mesmo_horario = (ev['inicio_min'] == ini_min and ev['fim_min'] == fim_min)
            mesmo_evento = (marcador_id in desc_ev) or (mesmo_horario and titulo_ev == titulo_esperado)
            if mesmo_evento and ev.get('id'):
                service.events().delete(calendarId=calendar_id, eventId=ev['id']).execute()
                invalidar_cache_dia(reserva.data)
                return True

        return False
    except Exception as e:
        print(f"Erro ao remover evento no Google Calendar: {e}")
        return False
