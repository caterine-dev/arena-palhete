from datetime import date, datetime, timedelta
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify
from flask_login import login_required, current_user
from app.models import db, Cliente, Reserva, Pagamento, PlanoMensalista, ContratoMensalista, Configuracao
from app.services.google_calendar import criar_evento, criar_evento_recorrente, invalidar_cache_dia
from app.services.google_sheets import sincronizar_reserva_avulsa, sincronizar_mensalista_mes
from app.services.disponibilidade import verificar_conflito_horario
from app.services.pagamentos import extrair_pagamento_misto, aplicar_itens_pagamento
from app.services.mensalidades import avaliar_status_mensalidade, gerar_reservas_contrato

clientes_bp = Blueprint('clientes', __name__, url_prefix='/clientes')


@clientes_bp.route('/buscar')
@login_required
def buscar():
    q = request.args.get('q', '').strip()
    clientes = []
    if q:
        clientes = (
            Cliente.query.filter(
                (Cliente.nome.ilike(f'%{q}%')) | (Cliente.telefone.ilike(f'%{q}%'))
            )
            .order_by(Cliente.nome.asc())
            .limit(10)
            .all()
        )
    return jsonify([{'id': c.id, 'nome': c.nome, 'telefone': c.telefone, 'tipo': c.tipo} for c in clientes])


@clientes_bp.route('/novo', methods=['GET', 'POST'])
@login_required
def novo():
    if request.method == 'POST':
        nome = request.form.get('nome', '').strip()
        telefone = request.form.get('telefone', '').strip()
        tipo = request.form.get('tipo', 'avulso').strip()

        if tipo not in ('avulso', 'mensalista', 'quinzenalista'):
            tipo = 'avulso'

        if not nome or not telefone:
            flash('Nome e telefone são obrigatórios.', 'error')
            return redirect(url_for('clientes.novo'))

        cliente = Cliente(nome=nome, telefone=telefone, tipo=tipo)
        db.session.add(cliente)
        db.session.flush()

        reservas_criadas = []
        datas_conflito = []
        contrato_criado = None
        primeira_data_contrato = None
        ja_no_google = request.form.get('ja_no_google') == 'on'

        if tipo in ['mensalista', 'quinzenalista']:
            plano_id_str = request.form.get('plano_id', '').strip()
            dia_semana = request.form.get('dia_semana', '').strip()
            hora_inicio_str = request.form.get('hora_inicio', '').strip()
            hora_fim_str = request.form.get('hora_fim', '').strip()
            data_inicio_str = request.form.get('data_inicio', '').strip()
            data_fim_str = request.form.get('data_fim', '').strip()

            if not all([plano_id_str, dia_semana, hora_inicio_str]):
                db.session.rollback()
                flash('Preencha o plano, o dia da semana e o horário de início.', 'error')
                return redirect(url_for('clientes.novo'))

            try:
                plano_id = int(plano_id_str)
                dia_semana_int = int(dia_semana)
                hora_inicio = datetime.strptime(hora_inicio_str, '%H:%M').time()
                data_inicio = datetime.strptime(data_inicio_str, '%Y-%m-%d').date() if data_inicio_str else date.today()
                data_final = datetime.strptime(data_fim_str, '%Y-%m-%d').date() if data_fim_str else None
            except ValueError:
                db.session.rollback()
                flash('Dados de data, hora ou plano inválidos.', 'error')
                return redirect(url_for('clientes.novo'))

            if data_final and data_final < data_inicio:
                db.session.rollback()
                flash('A data final deve ser igual ou posterior à data inicial.', 'error')
                return redirect(url_for('clientes.novo'))

            plano = db.session.get(PlanoMensalista, plano_id)
            if not plano:
                db.session.rollback()
                flash('Plano selecionado não encontrado.', 'error')
                return redirect(url_for('clientes.novo'))

            # Calcula hora_fim automaticamente pelo plano caso não tenha sido preenchida pelo navegador
            if hora_fim_str:
                try:
                    hora_fim = datetime.strptime(hora_fim_str, '%H:%M').time()
                except ValueError:
                    hora_fim = (datetime.combine(date.today(), hora_inicio) + timedelta(minutes=plano.duracao_minutos)).time()
            else:
                hora_fim = (datetime.combine(date.today(), hora_inicio) + timedelta(minutes=plano.duracao_minutos)).time()

            contrato = ContratoMensalista(
                cliente_id=cliente.id,
                plano_id=plano.id,
                frequencia=tipo,
                dia_semana=dia_semana_int,
                hora_inicio=hora_inicio,
                hora_fim=hora_fim,
                data_inicio=data_inicio,
                data_fim=data_final,
                status='ativo',
            )
            db.session.add(contrato)
            db.session.flush()
            contrato_criado = contrato

            primeira_data_contrato, reservas_criadas, datas_conflito = gerar_reservas_contrato(
                contrato,
                horizonte_dias=90,
                consultar_google=(not ja_no_google),
                ja_no_google=ja_no_google,
            )

        try:
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"Erro ao salvar cliente: {e}")
            flash('Erro ao salvar no banco de dados.', 'error')
            return redirect(url_for('clientes.novo'))

        # Sincroniza com Google Agenda em 1 ÚNICA chamada (ou mantém o já existente sem duplicar)
        if contrato_criado is not None and primeira_data_contrato is not None:
            if not ja_no_google:
                try:
                    criar_evento_recorrente(contrato_criado, nome, primeira_data_contrato)
                except Exception as e:
                    print(f"Erro ao sincronizar evento recorrente no Google Agenda: {e}")

            try:
                sincronizar_mensalista_mes(contrato_criado, usuario_nome=current_user.nome)
            except Exception as e:
                print(f"Erro ao sincronizar mensalista no Google Sheets: {e}")

        if datas_conflito:
            resumo_conflitos = ', '.join(datas_conflito[:5])
            if len(datas_conflito) > 5:
                resumo_conflitos += f' (+{len(datas_conflito) - 5})'
            flash(
                f'Cadastro de {nome} salvo! {len(reservas_criadas)} reserva(s) inicial(is) criada(s). '
                f'Datas já ocupadas foram ignoradas: {resumo_conflitos}.',
                'info',
            )
        else:
            flash(f'Cadastro de {nome} realizado com sucesso!', 'success')
        return redirect(url_for('agenda.index'))

    planos = PlanoMensalista.query.all()
    return render_template('clientes/novo.html', planos=planos)


@clientes_bp.route('/<int:cliente_id>')
@login_required
def ficha(cliente_id):
    cliente = db.get_or_404(Cliente, cliente_id)
    reservas = (
        Reserva.query.filter_by(cliente_id=cliente_id)
        .order_by(Reserva.data.desc(), Reserva.hora_inicio.desc())
        .limit(30)
        .all()
    )
    contrato = None
    if cliente.contratos:
        contrato = next((c for c in cliente.contratos if c.status == 'ativo'), None)

    hoje = date.today()
    mensalidade_mes = None
    status_mensalidade = None
    if contrato:
        mensalidade_mes = contrato.mensalidade_mes(hoje.month, hoje.year)
        status_mensalidade = avaliar_status_mensalidade(
            contrato, mes=hoje.month, ano=hoje.year, hoje=hoje, pagamento=mensalidade_mes
        )

    return render_template(
        'clientes/ficha.html',
        cliente=cliente,
        reservas=reservas,
        contrato=contrato,
        mensalidade_mes=mensalidade_mes,
        status_mensalidade=status_mensalidade,
        hoje=hoje,
    )


@clientes_bp.route('/<int:cliente_id>/editar', methods=['GET', 'POST'])
@login_required
def editar(cliente_id):
    cliente = db.get_or_404(Cliente, cliente_id)
    if request.method == 'POST':
        nome = request.form.get('nome', '').strip()
        telefone = request.form.get('telefone', '').strip()
        if not nome or not telefone:
            flash('Nome e telefone são obrigatórios.', 'error')
            return redirect(url_for('clientes.editar', cliente_id=cliente_id))

        cliente.nome = nome
        cliente.telefone = telefone
        db.session.commit()
        flash('Dados atualizados.', 'success')
        return redirect(url_for('clientes.ficha', cliente_id=cliente_id))
    return render_template('clientes/editar.html', cliente=cliente)


@clientes_bp.route('/reserva/nova', methods=['GET', 'POST'])
@login_required
def nova_reserva():
    if request.method == 'POST':
        modo_cliente = request.form.get('modo_cliente', 'existente').strip()
        cliente_id = request.form.get('cliente_id', type=int)
        novo_nome = request.form.get('novo_nome', '').strip()
        novo_telefone = request.form.get('novo_telefone', '').strip()

        data_str = request.form.get('data', '').strip()
        inicio_str = request.form.get('hora_inicio', '').strip()
        fim_str = request.form.get('hora_fim', '').strip()
        valor_str = request.form.get('valor', '0').strip().replace(',', '.')
        forma = request.form.get('forma_pagamento', 'pix').strip()
        status_pgto = request.form.get('status_pagamento', 'pago').strip()
        observacoes = request.form.get('observacoes', '').strip() or None

        if status_pgto not in ('pago', 'pendente'):
            status_pgto = 'pago'

        # 1. Valida cliente (existente ou cadastro rápido na mesma tela)
        cliente = None
        if modo_cliente == 'novo':
            if not novo_nome or not novo_telefone:
                flash('Informe o nome e o telefone do novo cliente.', 'error')
                return redirect(url_for('clientes.nova_reserva', data=data_str, hora=inicio_str))
        else:
            if not cliente_id:
                flash('Selecione um cliente da lista ou cadastre um novo cliente.', 'error')
                return redirect(url_for('clientes.nova_reserva', data=data_str, hora=inicio_str))
            cliente = db.session.get(Cliente, cliente_id)
            if not cliente:
                flash('Cliente não encontrado.', 'error')
                return redirect(url_for('clientes.nova_reserva', data=data_str, hora=inicio_str))

        # 2. Valida data, horário e valor
        try:
            valor = float(valor_str)
            if valor < 0:
                raise ValueError('Valor negativo')
            data_alvo = date.fromisoformat(data_str)
            hora_inicio = datetime.strptime(inicio_str, '%H:%M').time()
            hora_fim = datetime.strptime(fim_str, '%H:%M').time()
        except ValueError:
            flash('Data, horário ou valor inválido. Verifique os campos preenchidos.', 'error')
            return redirect(url_for('clientes.nova_reserva', cliente_id=cliente_id, data=data_str, hora=inicio_str))

        if hora_inicio == hora_fim:
            flash('O horário de término deve ser diferente do horário de início.', 'error')
            return redirect(url_for('clientes.nova_reserva', cliente_id=cliente_id, data=data_str, hora=inicio_str))

        forma_final, itens_pgto, erro_pgto = extrair_pagamento_misto(
            request.form,
            forma,
            valor,
            exigir_soma_exata=(status_pgto == 'pago'),
        )
        if erro_pgto:
            flash(erro_pgto, 'error')
            return redirect(url_for('clientes.nova_reserva', cliente_id=cliente_id, data=data_str, hora=inicio_str))

        # 3. Valida conflito tanto no banco local quanto no Google Agenda (antes de criar cliente)
        conflito = verificar_conflito_horario(data_alvo, hora_inicio, hora_fim, consultar_google=True)
        if conflito['conflito']:
            origem_txt = 'Google Agenda' if conflito['origem'] == 'google_calendar' else 'Agenda do Sistema'
            flash(f"Horário indisponível ({origem_txt}): {conflito['descricao']}.", 'error')
            return redirect(url_for('clientes.nova_reserva', cliente_id=cliente_id, data=data_str, hora=inicio_str))

        if modo_cliente == 'novo':
            cliente = Cliente(nome=novo_nome, telefone=novo_telefone, tipo='avulso')
            db.session.add(cliente)
            db.session.flush()

        reserva = Reserva(
            cliente_id=cliente.id,
            data=data_alvo,
            hora_inicio=hora_inicio,
            hora_fim=hora_fim,
            tipo='avulso',
            status='confirmada',
            observacoes=observacoes,
        )
        db.session.add(reserva)
        db.session.flush()

        pagamento = Pagamento(
            cliente_id=cliente.id,
            reserva_id=reserva.id,
            tipo='avulso',
            valor=valor,
            forma=forma_final,
            status=status_pgto,
        )
        db.session.add(pagamento)
        db.session.flush()
        aplicar_itens_pagamento(pagamento, forma_final, itens_pgto)
        db.session.commit()

        try:
            criar_evento(reserva, cliente.nome)
            invalidar_cache_dia(data_alvo)
        except Exception as e:
            print(f"Erro na integração com Google Agenda: {e}")

        sincronizar_reserva_avulsa(reserva, usuario_nome=current_user.nome)

        flash(f'Reserva de {cliente.nome} criada com sucesso!', 'success')
        return redirect(url_for('agenda.index', data=data_str))

    cliente_id = request.args.get('cliente_id', type=int)
    cliente = db.session.get(Cliente, cliente_id) if cliente_id else None
    hora_inicial = request.args.get('hora', '').strip()

    # Calcula hora fim padrão (+1h) se o usuário clicou em um horário livre da agenda
    hora_final_padrao = ''
    if hora_inicial:
        try:
            dt_ini = datetime.strptime(hora_inicial, '%H:%M')
            hora_final_padrao = (dt_ini + timedelta(hours=1)).strftime('%H:%M')
        except ValueError:
            hora_inicial = ''

    valor_legado = Configuracao.get('valor_avulso_hora', '150.00')
    configs = {
        'valor_1h': Configuracao.get('valor_avulso_1h', valor_legado),
        'valor_1h30': Configuracao.get('valor_avulso_1h30', '200.00'),
        'valor_2h': Configuracao.get('valor_avulso_2h', '250.00'),
    }

    return render_template(
        'clientes/nova_reserva.html',
        cliente=cliente,
        hoje=date.today().isoformat(),
        hora_inicial=hora_inicial,
        hora_final_padrao=hora_final_padrao,
        configs=configs,
    )
