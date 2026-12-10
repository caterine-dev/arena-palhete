import unicodedata
from datetime import datetime
from app.models import Reserva, Configuracao
from app.services.google_calendar import verificar_conflito_google


def _norm_txt(texto):
    t = unicodedata.normalize('NFKD', str(texto or '')).encode('ascii', 'ignore').decode('ascii')
    return ' '.join(t.lower().split())

DEFAULT_SEMANA_ABERTURA = '18:00'
DEFAULT_SEMANA_FECHAMENTO = '23:59'
DEFAULT_FDS_ABERTURA = '16:00'
DEFAULT_FDS_FECHAMENTO = '18:00'


def parse_hora_str_minutos(valor_str, default_str, is_fechamento=False):
    """Converte 'HH:MM' (ou apenas 'HH') em minutos desde 00:00. '23:59' no fechamento vira 1440 (fim do dia)."""
    raw = (valor_str or '').strip()
    if not raw:
        raw = default_str

    try:
        if ':' in raw:
            h, m = map(int, raw.split(':')[:2])
        else:
            h, m = int(raw), 0
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError('Hora fora da faixa')
    except ValueError:
        h, m = map(int, default_str.split(':'))
        raw = default_str

    minutos = h * 60 + m
    if is_fechamento and h == 23 and m == 59:
        minutos = 24 * 60
    elif is_fechamento and h == 0 and m == 0:
        minutos = 24 * 60

    texto = f"{h:02d}:{m:02d}"
    return minutos, texto


def obter_horario_funcionamento(data_alvo):
    """
    Retorna o expediente do dia selecionado conforme o dia da semana:
      - Segunda a Sexta (weekday 0..4): padrão 18:00 às 23:59
      - Sábado e Domingo (weekday 5..6): padrão 16:00 às 18:00
    """
    eh_fds = data_alvo.weekday() >= 5
    if eh_fds:
        ab_raw = Configuracao.get('fds_abertura', DEFAULT_FDS_ABERTURA)
        fe_raw = Configuracao.get('fds_fechamento', DEFAULT_FDS_FECHAMENTO)
        abre_min, abre_str = parse_hora_str_minutos(ab_raw, DEFAULT_FDS_ABERTURA, is_fechamento=False)
        fecha_min, fecha_str = parse_hora_str_minutos(fe_raw, DEFAULT_FDS_FECHAMENTO, is_fechamento=True)
        rotulo = 'Sáb–Dom'
    else:
        ab_raw = Configuracao.get('semana_abertura', DEFAULT_SEMANA_ABERTURA)
        fe_raw = Configuracao.get('semana_fechamento', DEFAULT_SEMANA_FECHAMENTO)
        abre_min, abre_str = parse_hora_str_minutos(ab_raw, DEFAULT_SEMANA_ABERTURA, is_fechamento=False)
        fecha_min, fecha_str = parse_hora_str_minutos(fe_raw, DEFAULT_SEMANA_FECHAMENTO, is_fechamento=True)
        rotulo = 'Seg–Sex'

    if fecha_min <= abre_min:
        if eh_fds:
            abre_min, abre_str = 16 * 60, '16:00'
            fecha_min, fecha_str = 18 * 60, '18:00'
        else:
            abre_min, abre_str = 18 * 60, '18:00'
            fecha_min, fecha_str = 24 * 60, '23:59'

    return {
        'abre_min': abre_min,
        'fecha_min': fecha_min,
        'abre_str': abre_str,
        'fecha_str': fecha_str,
        'eh_fds': eh_fds,
        'rotulo': rotulo,
    }


def para_minutos(hora_inicio, hora_fim):
    """Converte um par de objetos time para intervalo (inicio_min, fim_min) tratando virada de meia-noite."""
    ini = hora_inicio.hour * 60 + hora_inicio.minute
    fim = hora_fim.hour * 60 + hora_fim.minute
    if fim <= ini:
        fim += 24 * 60
    return ini, fim


def formatar_minutos(minutos, fim_do_dia_texto='23:59'):
    """Formata minutos desde 00:00 como HH:MM."""
    if minutos >= 24 * 60:
        return fim_do_dia_texto
    m = minutos % (24 * 60)
    return f"{m // 60:02d}:{m % 60:02d}"


def intervalos_sobrepoem(ini1, fim1, ini2, fim2):
    return ini1 < fim2 and fim1 > ini2


def verificar_conflito_horario(data_alvo, hora_inicio, hora_fim, ignorar_reserva_id=None, consultar_google=True):
    """
    Verifica se existe conflito de horário no banco local OU no Google Agenda.
    Retorna dict: {'conflito': bool, 'origem': str|None, 'descricao': str|None}
    """
    ini_req, fim_req = para_minutos(hora_inicio, hora_fim)

    query = Reserva.query.filter(
        Reserva.data == data_alvo,
        Reserva.status != 'cancelada',
    )
    if ignorar_reserva_id is not None:
        query = query.filter(Reserva.id != ignorar_reserva_id)

    for r in query.all():
        r_ini, r_fim = para_minutos(r.hora_inicio, r.hora_fim)
        if intervalos_sobrepoem(ini_req, fim_req, r_ini, r_fim):
            nome_cli = r.cliente.nome if r.cliente else 'Reserva existente'
            return {
                'conflito': True,
                'origem': 'sistema',
                'descricao': f"{nome_cli} ({r.hora_inicio.strftime('%H:%M')}–{r.hora_fim.strftime('%H:%M')})",
            }

    if consultar_google:
        ev = verificar_conflito_google(data_alvo, hora_inicio, hora_fim)
        if ev:
            h_ini_txt = (
                'Dia inteiro'
                if ev.get('dia_inteiro')
                else f"{ev['hora_inicio'].strftime('%H:%M')}–{ev['hora_fim'].strftime('%H:%M')}"
            )
            return {
                'conflito': True,
                'origem': 'google_calendar',
                'descricao': f"{ev['titulo']} ({h_ini_txt})",
            }

    return {'conflito': False, 'origem': None, 'descricao': None}


def _mesclar_intervalos(intervalos):
    if not intervalos:
        return []
    ordenados = sorted(intervalos, key=lambda x: (x[0], x[1]))
    mesclados = [ordenados[0]]
    for ini, fim in ordenados[1:]:
        ult_ini, ult_fim = mesclados[-1]
        if ini <= ult_fim:
            mesclados[-1] = (ult_ini, max(ult_fim, fim))
        else:
            mesclados.append((ini, fim))
    return mesclados


def montar_agenda_dia(abre_min, fecha_min, reservas_locais, eventos_google):
    """
    Combina reservas locais e eventos do Google Agenda dentro do expediente [abre_min, fecha_min]:
      - slots: timeline hora a hora dentro do expediente
      - horarios_disponiveis: lista de horários livres (mínimo 1h) clicáveis para reserva
      - faixas_livres: intervalos contínuos livres no dia (>= 30 min)
      - reservas_sincronizadas: set de IDs de reservas locais encontradas no Google Agenda
      - total_eventos_google_externos: quantidade de bloqueios vindos apenas do Google Agenda
    """
    if fecha_min <= abre_min:
        abre_min, fecha_min = 18 * 60, 24 * 60

    reservas_info = []
    for r in reservas_locais:
        r_ini, r_fim = para_minutos(r.hora_inicio, r.hora_fim)
        reservas_info.append({
            'reserva': r,
            'ini': r_ini,
            'fim': r_fim,
            'nome': (r.cliente.nome if r.cliente else '').strip(),
        })

    # Deduplica eventos do Google Agenda que já existem como reserva local
    reservas_sincronizadas = set()
    eventos_google_externos = []

    for ev in eventos_google:
        ev_ini = ev['inicio_min']
        ev_fim = ev['fim_min']
        ev_titulo_norm = _norm_txt(ev.get('titulo') or '')
        ev_desc_norm = _norm_txt(ev.get('descricao') or '')

        correspondente = None
        for rinfo in reservas_info:
            r = rinfo['reserva']
            if f"reserva #{r.id}" in ev_desc_norm:
                correspondente = r
                break
            mesmo_horario = (ev_ini == rinfo['ini'] and ev_fim == rinfo['fim'])
            if mesmo_horario:
                # Mesmo horário exato já ocupado pela reserva local (com ou sem acento no nome)
                correspondente = r
                break

        if correspondente is not None:
            reservas_sincronizadas.add(correspondente.id)
        else:
            eventos_google_externos.append(ev)

    # Todos os intervalos ocupados (sistema + Google Agenda) recortados para o expediente
    ocupados_brutos = []
    for rinfo in reservas_info:
        ocupados_brutos.append((rinfo['ini'], rinfo['fim']))
    for ev in eventos_google_externos:
        ocupados_brutos.append((ev['inicio_min'], ev['fim_min']))

    ocupados_recortados = []
    for ini, fim in ocupados_brutos:
        c_ini = max(ini, abre_min)
        c_fim = min(fim, fecha_min)
        if c_fim > c_ini:
            ocupados_recortados.append((c_ini, c_fim))

    ocupados_mesclados = _mesclar_intervalos(ocupados_recortados)

    # Faixas livres contínuas dentro do horário de funcionamento
    faixas_livres = []
    cursor = abre_min
    for ini, fim in ocupados_mesclados:
        if ini > cursor:
            dur = ini - cursor
            if dur >= 30:
                faixas_livres.append({
                    'inicio': formatar_minutos(cursor),
                    'fim': formatar_minutos(ini),
                    'inicio_min': cursor,
                    'fim_min': ini,
                    'duracao_min': dur,
                })
        cursor = max(cursor, fim)
    if cursor < fecha_min:
        dur = fecha_min - cursor
        if dur >= 30:
            faixas_livres.append({
                'inicio': formatar_minutos(cursor),
                'fim': formatar_minutos(fecha_min),
                'inicio_min': cursor,
                'fim_min': fecha_min,
                'duracao_min': dur,
            })

    # Horários disponíveis para reserva (mínimo 60 min livres, suportando inícios quebrados como 19:30, 21:30, 22:45)
    horarios_disponiveis = []
    vistos = set()

    for faixa in faixas_livres:
        f_ini = faixa['inicio_min']
        f_fim = faixa['fim_min']
        if (f_fim - f_ini) < 60:
            continue

        # 1) Se a faixa começa em minuto quebrado (ex: 19:30, 21:30, 22:45), inclui o início exato
        if f_ini % 60 != 0:
            h_txt = formatar_minutos(f_ini)
            if h_txt not in vistos:
                vistos.add(h_txt)
                horarios_disponiveis.append({
                    'hora': h_txt,
                    'hora_fim': formatar_minutos(min(f_ini + 60, f_fim)),
                })

        # 2) Inclui todas as horas cheias que cabem 1h completa dentro da faixa livre
        primeira_hora_cheia = ((f_ini + 59) // 60) * 60
        t = primeira_hora_cheia
        while t + 60 <= f_fim:
            h_txt = formatar_minutos(t)
            if h_txt not in vistos:
                vistos.add(h_txt)
                horarios_disponiveis.append({
                    'hora': h_txt,
                    'hora_fim': formatar_minutos(min(t + 60, f_fim)),
                })
            t += 60

    horarios_disponiveis.sort(key=lambda item: item['hora'])

    # Monta a timeline hora a hora dentro do expediente [abre_min, fecha_min)
    hora_ini_grade = abre_min // 60
    hora_fim_grade = (fecha_min - 1) // 60  # ex: 18:00 (1080) -> última linha 17:00; 23:59 (1440) -> última linha 23:00

    slots = []
    for idx, hora in enumerate(range(hora_ini_grade, hora_fim_grade + 1)):
        slot_ini = max(hora * 60, abre_min)
        slot_fim = min((hora + 1) * 60, fecha_min)
        hora_str = f"{hora:02d}:00"
        primeiro_slot = (idx == 0)

        # Reservas locais que começam neste slot (ou começaram antes da abertura e invadem o primeiro slot)
        reservas_no_slot = [
            rinfo['reserva']
            for rinfo in reservas_info
            if (slot_ini <= rinfo['ini'] < slot_fim)
            or (primeiro_slot and rinfo['ini'] < slot_ini < rinfo['fim'])
        ]
        reservas_no_slot.sort(key=lambda r: (r.hora_inicio.hour, r.hora_inicio.minute))

        # Eventos externos do Google que começam neste slot (ou começaram antes da abertura e invadem o primeiro slot)
        google_no_slot = [
            ev
            for ev in eventos_google_externos
            if (ev.get('dia_inteiro') and primeiro_slot)
            or (
                not ev.get('dia_inteiro')
                and (
                    (slot_ini <= ev['inicio_min'] < slot_fim)
                    or (primeiro_slot and ev['inicio_min'] < slot_ini < ev['fim_min'])
                )
            )
        ]

        # Continuações de itens iniciados em slots anteriores da grade
        continuacoes = []
        if not primeiro_slot:
            for rinfo in reservas_info:
                if rinfo['ini'] < slot_ini < rinfo['fim']:
                    r = rinfo['reserva']
                    continuacoes.append({
                        'origem': 'sistema',
                        'titulo': rinfo['nome'] or 'Reserva',
                        'inicio': r.hora_inicio.strftime('%H:%M'),
                        'fim': r.hora_fim.strftime('%H:%M'),
                        'fim_min': rinfo['fim'],
                    })
            for ev in eventos_google_externos:
                if ev.get('dia_inteiro'):
                    continuacoes.append({
                        'origem': 'google_calendar',
                        'titulo': ev['titulo'],
                        'inicio': '00:00',
                        'fim': '23:59',
                        'fim_min': 24 * 60,
                        'dia_inteiro': True,
                    })
                elif ev['inicio_min'] < slot_ini < ev['fim_min']:
                    continuacoes.append({
                        'origem': 'google_calendar',
                        'titulo': ev['titulo'],
                        'inicio': ev['hora_inicio'].strftime('%H:%M'),
                        'fim': ev['hora_fim'].strftime('%H:%M'),
                        'fim_min': ev['fim_min'],
                        'dia_inteiro': False,
                    })

        ocupado = bool(reservas_no_slot or google_no_slot or continuacoes)

        # Se este slot está ocupado parcialmente e há uma faixa livre de >= 60 min iniciando dentro dele (ex: 19:30, 21:30, 22:45)
        livre_a_partir = None
        if ocupado:
            for faixa in faixas_livres:
                if slot_ini < faixa['inicio_min'] < slot_fim and faixa['duracao_min'] >= 60:
                    livre_a_partir = faixa['inicio']
                    break

        slots.append({
            'hora': hora,
            'hora_str': hora_str,
            'reservas': reservas_no_slot,
            'eventos_google': google_no_slot,
            'continuacoes': continuacoes,
            'ocupado': ocupado,
            'livre_a_partir': livre_a_partir,
        })

    return {
        'slots': slots,
        'horarios_disponiveis': horarios_disponiveis,
        'faixas_livres': faixas_livres,
        'reservas_sincronizadas': reservas_sincronizadas,
        'total_eventos_google_externos': len(eventos_google_externos),
    }
