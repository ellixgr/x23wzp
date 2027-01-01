from flask import Flask, render_template_string, jsonify, request, redirect, url_for, session
from pymongo import MongoClient
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv
import os
import re
import uuid
import requests
from datetime import datetime, timedelta, timezone

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "mude-essa-chave-em-producao")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("FLASK_ENV") == "production" or bool(os.getenv("RENDER")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

ADMIN_SENHA = os.getenv("ADMIN_SENHA", "admin123")
MP_TOKEN = os.getenv("MP_TOKEN", "")
ADSTERRA_NO_18_URL = os.getenv("ADSTERRA_NO_18_URL", "https://rm358.com/4/12359049?var=no18")
CAPA_PADRAO = "https://files.catbox.moe/uw9r9l.png"

AD_GRATIS_UNLOCK = "https://full-measure.org/4/5f6de430d75a855ddff7717775ff4ae3"
AD_GRATIS_ENDED = "https://asiafilm.org/4/5875f3c51a281666d53e659422973930"
AD_GRATIS_FULLSCREEN = "https://asiafilm.org/4/8b4a6a2776963b1423e3699abe0c63e0"

PLANOS_VIP = {
    "1h": {
        "nome": "Passe 1 Hora",
        "valor": 5.00,
        "duracao": timedelta(hours=1),
        "label": "1 hora",
        "beneficios": "Todos os vídeos VIP liberados sem anúncios por 1 hora.",
    },
    "7d": {
        "nome": "Semanal",
        "valor": 10.00,
        "duracao": timedelta(days=7),
        "label": "1 semana",
        "beneficios": "Acesso total ao catálogo VIP + novos uploads por 7 dias.",
    },
    "30d": {
        "nome": "Mensal",
        "valor": 35.00,
        "duracao": timedelta(days=30),
        "label": "1 mês",
        "beneficios": "Melhor custo-benefício: 30 dias de acesso VIP contínuo.",
    },
    "365d": {
        "nome": "Anual",
        "valor": 200.00,
        "duracao": timedelta(days=365),
        "label": "1 ano",
        "beneficios": "365 dias de acesso VIP completo + prioridade em novidades.",
    },
}

mongo_uri = os.getenv("MONGO_URI")
client = MongoClient(mongo_uri, serverSelectionTimeoutMS=5000)
db = client["video_site"]

usuarios_collection = db["usuarios"]
videos_collection = db["videos"]
videos_gratis_collection = db["videos_gratis"]
envios_collection = db["envios_criadores"]
suporte_collection = db["suporte"]
assinaturas_collection = db["assinaturas_vip"]

try:
    usuarios_collection.create_index("email_norm", unique=True)
    usuarios_collection.create_index("username_norm", unique=True)
    assinaturas_collection.create_index("payment_id", unique=True)
except Exception:
    pass


def agora_utc():
    return datetime.now(timezone.utc)


def normalizar_data(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def usuario_logado():
    uid = session.get("usuario_id")
    if not uid:
        return None
    user = usuarios_collection.find_one({"id": uid})
    if not user:
        return None
    exp = normalizar_data(user.get("vip_expires_at"))
    is_vip = bool(exp and exp > agora_utc())
    user["is_vip"] = is_vip
    user["vip_expires_at_norm"] = exp
    return user


def validar_username(username):
    return bool(re.fullmatch(r"[a-zA-Z0-9._-]{3,24}", username or ""))


def validar_email(email):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or ""))


@app.after_request
def adicionar_seguranca(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@app.route("/health")
def health():
    return "OK", 200


@app.route("/idade-18", methods=["POST"])
def confirmar_idade_18():
    data = request.get_json(silent=True) or {}
    aceitou = bool(data.get("maior_18"))
    if aceitou:
        session["idade_18_ok"] = True
        return jsonify({"ok": True})
    session.pop("idade_18_ok", None)
    return jsonify({"ok": False, "redirect": ADSTERRA_NO_18_URL})


@app.route("/auth/cadastrar", methods=["POST"])
def cadastrar():
    email = (request.form.get("email") or "").strip().lower()
    username = (request.form.get("username") or "").strip()
    senha = request.form.get("senha") or ""

    if not validar_email(email):
        return jsonify({"sucesso": False, "erro": "Informe um Gmail/e-mail válido."}), 400
    if not validar_username(username):
        return jsonify({"sucesso": False, "erro": "Usuário: 3 a 24 caracteres (letras, números, . _ -)."}), 400
    if len(senha) < 6:
        return jsonify({"sucesso": False, "erro": "Crie uma senha com pelo menos 6 caracteres."}), 400

    username_norm = username.lower()
    if usuarios_collection.find_one({"$or": [{"email_norm": email}, {"username_norm": username_norm}]}):
        return jsonify({"sucesso": False, "erro": "E-mail ou usuário já cadastrado. Use Entrar."}), 409

    user_id = str(uuid.uuid4())
    usuarios_collection.insert_one({
        "id": user_id,
        "email": email,
        "email_norm": email,
        "username": username,
        "username_norm": username_norm,
        "senha_hash": generate_password_hash(senha),
        "vip_expires_at": None,
        "vip_plano": None,
        "criado_em": agora_utc(),
    })
    session.permanent = True
    session["usuario_id"] = user_id
    return jsonify({"sucesso": True, "username": username})


@app.route("/auth/entrar", methods=["POST"])
def entrar():
    identificador = (request.form.get("identificador") or "").strip().lower()
    senha = request.form.get("senha") or ""

    user = usuarios_collection.find_one({
        "$or": [{"email_norm": identificador}, {"username_norm": identificador}]
    })
    if not user or not check_password_hash(user.get("senha_hash", ""), senha):
        return jsonify({"sucesso": False, "erro": "E-mail/usuário ou senha inválidos."}), 401

    session.permanent = True
    session["usuario_id"] = user["id"]
    return jsonify({"sucesso": True, "username": user["username"]})


@app.route("/auth/sair", methods=["POST"])
def sair():
    session.pop("usuario_id", None)
    return jsonify({"sucesso": True})


@app.route("/")
def index():
    user = usuario_logado()
    videos_vip = list(videos_collection.find({}, {"_id": 0}).sort("criado_em", -1))
    videos_gratis = list(videos_gratis_collection.find({}, {"_id": 0}).sort("criado_em", -1))

    idade_18_ok = bool(session.get("idade_18_ok"))
    is_vip = bool(user and user["is_vip"])
    vip_restante = ""
    if is_vip and user.get("vip_expires_at_norm"):
        delta = user["vip_expires_at_norm"] - agora_utc()
        horas = max(1, int(delta.total_seconds() // 3600))
        dias = horas // 24
        vip_restante = f"{dias}d {horas % 24}h" if dias > 0 else f"{horas}h"

    return render_template_string(
        HTML_SITE,
        user=user,
        is_vip=is_vip,
        vip_restante=vip_restante,
        idade_18_ok=idade_18_ok,
        videos_vip=videos_vip,
        videos_gratis=videos_gratis,
        planos=PLANOS_VIP,
        likes_usuario=session.get("likes_usuario", []),
        ad_gratis_unlock=AD_GRATIS_UNLOCK,
        ad_gratis_ended=AD_GRATIS_ENDED,
        ad_gratis_fullscreen=AD_GRATIS_FULLSCREEN,
        adsterra_no_18_url=ADSTERRA_NO_18_URL,
    )


@app.route("/curtir-video/<tipo>/<video_id>", methods=["POST"])
def curtir_video(tipo, video_id):
    likes = session.get("likes_usuario", [])
    if video_id in likes:
        return jsonify({"sucesso": False, "erro": "Você já curtiu este vídeo."}), 400
    col = videos_collection if tipo == "vip" else videos_gratis_collection
    res = col.update_one({"id": video_id}, {"$inc": {"likes": 1}})
    if res.modified_count == 0:
        return jsonify({"sucesso": False, "erro": "Vídeo não encontrado."}), 404
    likes.append(video_id)
    session["likes_usuario"] = likes
    session.modified = True
    doc = col.find_one({"id": video_id}, {"likes": 1, "_id": 0})
    return jsonify({"sucesso": True, "likes": doc.get("likes", 1)})


@app.route("/incrementar-view/<tipo>/<video_id>", methods=["POST"])
def incrementar_view(tipo, video_id):
    col = videos_collection if tipo == "vip" else videos_gratis_collection
    col.update_one({"id": video_id}, {"$inc": {"views": 1}})
    return jsonify({"sucesso": True})


@app.route("/iniciar-anuncio-gratis/<video_id>", methods=["POST"])
def iniciar_anuncio_gratis(video_id):
    if not videos_gratis_collection.find_one({"id": video_id}, {"_id": 1}):
        return jsonify({"sucesso": False, "erro": "Vídeo gratuito não encontrado."}), 404
    pendentes = session.get("anuncios_pendentes", {})
    pendentes[video_id] = agora_utc().timestamp()
    session["anuncios_pendentes"] = pendentes
    session.modified = True
    return jsonify({"sucesso": True, "ad_url": AD_GRATIS_UNLOCK})


@app.route("/confirmar-retorno-gratis/<video_id>", methods=["POST"])
def confirmar_retorno_gratis(video_id):
    doc = videos_gratis_collection.find_one({"id": video_id}, {"url_video": 1, "_id": 0})
    if not doc:
        return jsonify({"sucesso": False, "erro": "Vídeo gratuito não encontrado."}), 404

    pendentes = session.get("anuncios_pendentes", {})
    if video_id not in pendentes:
        return jsonify({"sucesso": False, "erro": "Clique em Ver Anúncio primeiro."}), 400

    pendentes.pop(video_id, None)
    session["anuncios_pendentes"] = pendentes
    session.modified = True
    return jsonify({"sucesso": True, "url_video": doc.get("url_video", "")})


@app.route("/gerar-pix-vip", methods=["POST"])
def gerar_pix_vip():
    user = usuario_logado()
    if not user:
        return jsonify({"sucesso": False, "erro": "Crie sua conta ou faça login antes de assinar o VIP."}), 401

    plano_id = (request.form.get("plano_id") or "").strip()
    plano = PLANOS_VIP.get(plano_id)
    if not plano:
        return jsonify({"sucesso": False, "erro": "Plano VIP inválido."}), 400

    if not MP_TOKEN:
        return jsonify({"sucesso": False, "erro": "MP_TOKEN não configurado no servidor."}), 500

    headers = {
        "Authorization": f"Bearer {MP_TOKEN}",
        "Content-Type": "application/json",
        "X-Idempotency-Key": str(uuid.uuid4()),
    }
    payload = {
        "transaction_amount": round(float(plano["valor"]), 2),
        "description": f"Acesso VIP {plano['nome']} - @{user['username']}",
        "payment_method_id": "pix",
        "payer": {"email": user["email"]},
    }

    try:
        resp = requests.post("https://api.mercadopago.com/v1/payments", headers=headers, json=payload, timeout=12)
        dados = resp.json()
        if resp.status_code != 201:
            return jsonify({"sucesso": False, "erro": "Falha ao criar Pix no Mercado Pago."}), 502

        payment_id = str(dados.get("id"))
        pix_code = dados["point_of_interaction"]["transaction_data"]["qr_code"]

        assinaturas_collection.insert_one({
            "payment_id": payment_id,
            "usuario_id": user["id"],
            "username": user["username"],
            "email": user["email"],
            "plano_id": plano_id,
            "plano_nome": plano["nome"],
            "valor": plano["valor"],
            "status": "pendente",
            "aplicado": False,
            "criado_em": agora_utc(),
        })
        return jsonify({
            "sucesso": True,
            "payment_id": payment_id,
            "pix_code": pix_code,
            "plano_nome": plano["nome"],
            "valor": f"{plano['valor']:.2f}",
        })
    except Exception as e:
        return jsonify({"sucesso": False, "erro": f"Erro ao gerar Pix: {e}"}), 500


@app.route("/checar-pagamento-vip/<payment_id>", methods=["GET"])
def checar_pagamento_vip(payment_id):
    user = usuario_logado()
    if not user:
        return jsonify({"aprovado": False, "erro": "Sessão expirada."}), 401

    reg = assinaturas_collection.find_one({"payment_id": payment_id, "usuario_id": user["id"]})
    if not reg:
        return jsonify({"aprovado": False})

    if reg.get("status") == "aprovado" and reg.get("aplicado"):
        return jsonify({"aprovado": True})

    if not MP_TOKEN:
        return jsonify({"aprovado": False})

    try:
        headers = {"Authorization": f"Bearer {MP_TOKEN}"}
        resp = requests.get(f"https://api.mercadopago.com/v1/payments/{payment_id}", headers=headers, timeout=12)
        if resp.status_code != 200:
            return jsonify({"aprovado": False})

        mp_data = resp.json()
        if mp_data.get("status") == "approved":
            plano = PLANOS_VIP.get(reg.get("plano_id"))
            if not plano:
                return jsonify({"aprovado": False})

            lock = assinaturas_collection.find_one_and_update(
                {"payment_id": payment_id, "aplicado": False},
                {"$set": {"status": "aprovado", "aplicado": True, "aprovado_em": agora_utc()}},
            )
            if lock:
                atual = usuarios_collection.find_one({"id": user["id"]})
                base_dt = normalizar_data(atual.get("vip_expires_at")) if atual else None
                agora = agora_utc()
                inicio = base_dt if (base_dt and base_dt > agora) else agora
                nova_expiracao = inicio + plano["duracao"]

                usuarios_collection.update_one(
                    {"id": user["id"]},
                    {"$set": {"vip_expires_at": nova_expiracao, "vip_plano": plano["nome"]}},
                )
            return jsonify({"aprovado": True})
    except Exception:
        pass

    return jsonify({"aprovado": False})


@app.route("/enviar-video-criador", methods=["POST"])
def enviar_video_criador():
    nome = (request.form.get("nome") or "").strip()
    gmail = (request.form.get("gmail") or "").strip().lower()
    chave_pix = (request.form.get("chave_pix") or "").strip()
    titulo = (request.form.get("titulo") or "").strip()
    url_video = (request.form.get("url_video") or "").strip()
    autorizacao = request.form.get("autorizacao")

    if not autorizacao or not nome or not gmail or not chave_pix or not titulo or not url_video:
        return jsonify({"sucesso": False, "erro": "Preencha todos os campos e confirme a autoria/autorização."}), 400

    try:
        preco_criador = max(1.0, float(request.form.get("preco", "10.00")))
    except ValueError:
        return jsonify({"sucesso": False, "erro": "Preço inválido."}), 400

    envios_collection.insert_one({
        "id": str(uuid.uuid4()),
        "nome": nome,
        "gmail": gmail,
        "chave_pix": chave_pix,
        "titulo": titulo,
        "url_video": url_video,
        "preco_criador": preco_criador,
        "preco_final": preco_criador + 5.0,
        "status": "pendente",
        "criado_em": agora_utc(),
    })
    return jsonify({"sucesso": True})


@app.route("/enviar-suporte", methods=["POST"])
def enviar_suporte():
    nome = (request.form.get("nome") or "").strip()
    gmail = (request.form.get("gmail") or "").strip().lower()
    mensagem = (request.form.get("mensagem") or "").strip()[:120]
    if not nome or not gmail or not mensagem:
        return jsonify({"sucesso": False, "erro": "Preencha todos os campos."}), 400
    suporte_collection.insert_one({
        "id": str(uuid.uuid4()),
        "nome": nome,
        "gmail": gmail,
        "mensagem": mensagem,
        "criado_em": agora_utc(),
    })
    return jsonify({"sucesso": True})


# ==========================================
# ADMIN
# ==========================================
def requer_admin(fn):
    def wrapper(*args, **kwargs):
        if not session.get("admin_logado"):
            return redirect(url_for("admin_login"))
        return fn(*args, **kwargs)
    wrapper.__name__ = fn.__name__
    return wrapper


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    erro = ""
    if request.method == "POST":
        if (request.form.get("senha") or "").strip() == ADMIN_SENHA.strip():
            session["admin_logado"] = True
            return redirect(url_for("admin_dashboard"))
        erro = "Senha incorreta."
    return render_template_string(LOGIN_HTML, erro=erro)


@app.route("/admin/logout")
def admin_logout():
    session.pop("admin_logado", None)
    return redirect(url_for("admin_login"))


@app.route("/admin")
@requer_admin
def admin_dashboard():
    videos_vip = list(videos_collection.find({}, {"_id": 0}).sort("criado_em", -1))
    videos_gratis = list(videos_gratis_collection.find({}, {"_id": 0}).sort("criado_em", -1))
    envios = list(envios_collection.find({}, {"_id": 0}).sort("criado_em", -1))
    mensagens = list(suporte_collection.find({}, {"_id": 0}).sort("criado_em", -1))
    assinaturas = list(assinaturas_collection.find({"status": "aprovado"}, {"_id": 0}).sort("aprovado_em", -1))

    agora = agora_utc()
    usuarios_vip = []
    for u in usuarios_collection.find({}, {"_id": 0, "senha_hash": 0}):
        exp = normalizar_data(u.get("vip_expires_at"))
        if exp and exp > agora:
            u["exp_fmt"] = exp.strftime("%d/%m/%Y %H:%M UTC")
            usuarios_vip.append(u)

    return render_template_string(
        DASHBOARD_HTML,
        videos_vip=videos_vip,
        videos_gratis=videos_gratis,
        envios=envios,
        mensagens=mensagens,
        assinaturas=assinaturas,
        usuarios_vip=usuarios_vip,
    )


@app.route("/admin/adicionar", methods=["GET", "POST"])
@requer_admin
def admin_adicionar():
    erro = ""
    if request.method == "POST":
        tipo = request.form.get("tipo_video", "vip")
        titulo = (request.form.get("titulo") or "").strip()
        url_video = (request.form.get("url_video") or "").strip()
        thumbnail = (request.form.get("thumbnail_link") or "").strip() or CAPA_PADRAO
        duracao = (request.form.get("duracao") or "").strip()
        tamanho = (request.form.get("tamanho") or "").strip()

        if not titulo or not url_video:
            erro = "Preencha título e URL do vídeo."
        else:
            doc = {
                "id": str(uuid.uuid4()),
                "titulo": titulo,
                "url_video": url_video,
                "thumbnail": thumbnail,
                "duracao": duracao,
                "tamanho": tamanho,
                "views": 0,
                "likes": 0,
                "criado_em": agora_utc(),
            }
            col = videos_gratis_collection if tipo == "gratis" else videos_collection
            col.insert_one(doc)
            return redirect(url_for("admin_dashboard"))
    return render_template_string(ADICIONAR_HTML, erro=erro)


@app.route("/admin/editar/<tipo>/<video_id>", methods=["GET", "POST"])
@requer_admin
def admin_editar(tipo, video_id):
    col = videos_collection if tipo == "vip" else videos_gratis_collection
    video = col.find_one({"id": video_id}, {"_id": 0})
    if not video:
        return redirect(url_for("admin_dashboard"))

    erro = ""
    if request.method == "POST":
        novo_tipo = request.form.get("tipo_video", tipo)
        titulo = (request.form.get("titulo") or "").strip()
        url_video = (request.form.get("url_video") or "").strip()
        thumbnail = (request.form.get("thumbnail_link") or "").strip() or CAPA_PADRAO
        duracao = (request.form.get("duracao") or "").strip()
        tamanho = (request.form.get("tamanho") or "").strip()
        try:
            views = max(0, int(request.form.get("views", video.get("views", 0))))
            likes = max(0, int(request.form.get("likes", video.get("likes", 0))))
        except ValueError:
            views = int(video.get("views", 0))
            likes = int(video.get("likes", 0))

        if not titulo or not url_video:
            erro = "Preencha título e URL do vídeo."
        else:
            atualizado = {
                "id": video["id"],
                "titulo": titulo,
                "url_video": url_video,
                "thumbnail": thumbnail,
                "duracao": duracao,
                "tamanho": tamanho,
                "views": views,
                "likes": likes,
                "criado_em": video.get("criado_em", agora_utc()),
            }
            destino = videos_gratis_collection if novo_tipo == "gratis" else videos_collection
            if novo_tipo != tipo:
                col.delete_one({"id": video_id})
                destino.insert_one(atualizado)
            else:
                col.update_one({"id": video_id}, {"$set": atualizado})
            return redirect(url_for("admin_dashboard"))

    return render_template_string(EDITAR_HTML, video=video, tipo=tipo, erro=erro)


@app.route("/admin/excluir/<tipo>/<video_id>")
@requer_admin
def admin_excluir(tipo, video_id):
    col = videos_collection if tipo == "vip" else videos_gratis_collection
    col.delete_one({"id": video_id})
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/revogar-vip/<usuario_id>")
@requer_admin
def admin_revogar_vip(usuario_id):
    usuarios_collection.update_one({"id": usuario_id}, {"$set": {"vip_expires_at": None, "vip_plano": None}})
    return redirect(url_for("admin_dashboard"))


HTML_SITE = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>FLOW VIP & Grátis</title>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.0.0/css/all.min.css">
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', sans-serif; }
    body { background: #090c10; color: #f3f4f6; min-height: 100vh; }
    .blur-gate { filter: blur(12px); pointer-events: none; user-select: none; }
    header { position: sticky; top: 0; z-index: 50; background: rgba(12,16,22,.92); backdrop-filter: blur(12px); border-bottom: 1px solid #1f2733; padding: 13px 16px; display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-between; align-items: center; }
    .brand { font-weight: 800; color: #25d366; font-size: 18px; display: flex; align-items: center; gap: 8px; }
    .nav-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    .btn { border: none; border-radius: 11px; padding: 9px 14px; font-weight: 700; font-size: 13px; cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 6px; transition: transform .15s ease, opacity .15s ease; }
    .btn:active { transform: scale(.97); }
    .btn-green { background: linear-gradient(135deg, #25d366, #16a34a); color: #05110a; }
    .btn-dark { background: #18202c; color: #f3f4f6; border: 1px solid #2c3748; }
    .pill-vip { background: rgba(37,211,102,.14); color: #4ade80; border: 1px solid rgba(37,211,102,.4); padding: 6px 12px; border-radius: 999px; font-size: 12px; font-weight: 700; }
    main { max-width: 720px; margin: 0 auto; padding: 20px 14px 70px; }
    .hero-vip { background: linear-gradient(145deg, #121a24, #0e131b); border: 1px solid #243244; border-radius: 18px; padding: 16px 18px; margin: 22px 0; display: flex; flex-wrap: wrap; gap: 12px; justify-content: space-between; align-items: center; }
    .hero-vip h2 { font-size: 16px; color: #fff; }
    .hero-vip p { font-size: 13px; color: #9ca3af; margin-top: 3px; }
    .banner-slot { display: flex; flex-direction: column; align-items: center; gap: 14px; margin: 20px 0; padding: 12px; background: #0e131b; border: 1px solid #1e2736; border-radius: 14px; overflow-x: auto; }
    .section-title { font-size: 17px; font-weight: 800; margin: 22px 0 12px; display: flex; align-items: center; gap: 8px; }
    .video-card { background: #11161f; border: 1px solid #202938; border-radius: 16px; overflow: hidden; margin-bottom: 18px; }
    .video-head { padding: 12px 14px; display: flex; justify-content: space-between; gap: 10px; font-size: 14px; font-weight: 700; }
    .video-box { position: relative; width: 100%; aspect-ratio: 16/9; background: #000; }
    .video-box video { width: 100%; height: 100%; object-fit: cover; }
    .lock-overlay { position: absolute; inset: 0; background-size: cover; background-position: center; display: flex; align-items: center; justify-content: center; }
    .lock-overlay::before { content: ""; position: absolute; inset: 0; background: rgba(0,0,0,.74); backdrop-filter: blur(5px); }
    .lock-inner { position: relative; z-index: 2; text-align: center; padding: 16px; display: flex; flex-direction: column; gap: 8px; align-items: center; }
    .video-foot { padding: 10px 14px; display: flex; justify-content: space-between; color: #9ca3af; font-size: 13px; border-top: 1px solid #202938; }
    .like-btn { background: none; border: none; color: #f3f4f6; cursor: pointer; font-weight: 700; }
    .plan-option { width: 100%; text-align: left; background: #0c1016; border: 1px solid #263244; border-radius: 14px; padding: 14px; color: #fff; cursor: pointer; margin-bottom: 10px; display: flex; justify-content: space-between; align-items: center; }
    .plan-option:hover { border-color: #25d366; }
    .plan-option small { display: block; color: #9ca3af; font-size: 12px; margin-top: 3px; }
    .plan-price { color: #25d366; font-size: 18px; font-weight: 800; white-space: nowrap; }
    .loader-box { text-align: center; padding: 24px 10px; }
    .spinner { width: 38px; height: 38px; border: 4px solid #1f2937; border-top-color: #25d366; border-radius: 50%; animation: spin .8s linear infinite; margin: 0 auto 12px; }
    @keyframes spin { to { transform: rotate(360deg); } }
    .modal { display: none; position: fixed; inset: 0; z-index: 999; background: rgba(0,0,0,.82); backdrop-filter: blur(6px); align-items: center; justify-content: center; padding: 16px; }
    .modal.show { display: flex; }
    .modal-box { background: #121822; border: 1px solid #2a3648; border-radius: 18px; max-width: 440px; width: 100%; padding: 24px; position: relative; max-height: 90vh; overflow-y: auto; }
    .modal-box h3 { margin-bottom: 12px; font-size: 19px; color: #25d366; }
    .field { margin-bottom: 12px; }
    .field label { display: block; font-size: 12px; color: #9ca3af; margin-bottom: 5px; }
    .field input, .field textarea { width: 100%; padding: 11px; border-radius: 10px; border: 1px solid #2a3648; background: #0a0e14; color: #fff; }
    .close-x { position: absolute; top: 14px; right: 14px; background: #1d2634; color: #fff; border: none; width: 32px; height: 32px; border-radius: 50%; cursor: pointer; }
    .age-modal { display: flex; position: fixed; inset: 0; z-index: 2000; background: rgba(5,7,10,.72); backdrop-filter: blur(10px); align-items: center; justify-content: center; padding: 16px; }
    .age-box { background: #121720; border: 2px solid #25d366; border-radius: 20px; max-width: 420px; width: 100%; padding: 28px; text-align: center; }
    .age-btns { display: flex; gap: 12px; margin-top: 20px; }
    .age-btns button { flex: 1; padding: 13px; border-radius: 12px; font-weight: 800; font-size: 15px; cursor: pointer; border: none; }
    .toast-box { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%) translateY(20px); z-index: 3000; background: #111923; border: 1px solid #25d366; color: #f3f4f6; padding: 13px 18px; border-radius: 14px; font-size: 14px; font-weight: 700; box-shadow: 0 12px 30px rgba(0,0,0,.6); opacity: 0; pointer-events: none; transition: all .25s ease; max-width: 92vw; text-align: center; }
    .toast-box.show { opacity: 1; transform: translateX(-50%) translateY(0); }
    .toast-box.erro { border-color: #ef4444; color: #fecaca; }
    footer { text-align: center; color: #6b7280; font-size: 13px; padding: 24px 14px 40px; border-top: 1px solid #1a222e; }
    footer a { color: #25d366; margin: 0 8px; text-decoration: none; }
  </style>
</head>
<body>

{% if not idade_18_ok %}
<div class="age-modal" id="ageGate">
  <div class="age-box">
    <div style="font-size:38px;margin-bottom:8px;">🔞</div>
    <h2 style="margin-bottom:10px;">Conteúdo Exclusivo +18</h2>
    <p style="font-size:14px;color:#cbd5e1;line-height:1.5;">Este site contém materiais destinados exclusivamente a maiores de 18 anos. Você confirma que tem 18 anos ou mais?</p>
    <div class="age-btns">
      <button style="background:#25d366;color:#06110a;" onclick="responderIdade(true)">Sim, tenho +18</button>
      <button style="background:#dc2626;color:#fff;" onclick="responderIdade(false)">Não</button>
    </div>
  </div>
</div>
{% endif %}

<div id="siteShell" class="{% if not idade_18_ok %}blur-gate{% endif %}">
  <header>
    <div class="brand"><i class="fa-solid fa-play-circle"></i> FLOW VIP</div>
    <div class="nav-actions">
      {% if user %}
        {% if is_vip %}
          <span class="pill-vip"><i class="fa-solid fa-crown"></i> VIP ({{ vip_restante }})</span>
        {% else %}
          <span class="pill-vip" style="color:#9ca3af;border-color:#374151;background:rgba(255,255,255,.04);">Grátis</span>
        {% endif %}
        <span style="font-size:13px;color:#d1d5db;">@{{ user.username }}</span>
        <button class="btn btn-dark" onclick="sairConta()">Sair</button>
      {% else %}
        <button class="btn btn-dark" onclick="abrirModal('modalAuth')"><i class="fa-solid fa-user"></i> Entrar / Criar</button>
      {% endif %}
      <button class="btn btn-green" onclick="abrirModal('modalPlanos')"><i class="fa-solid fa-crown"></i> Assinar VIP por R$ 5</button>
      <button class="btn btn-dark" onclick="abrirModal('modalCriador')"><i class="fa-solid fa-cloud-arrow-up"></i> Enviar</button>
    </div>
  </header>

  <main>
    <div class="section-title"><i class="fa-solid fa-gift" style="color:#25d366;"></i> Vídeos Gratuitos (Anúncio Obrigatório)</div>
    {% for v in videos_gratis %}
    <article class="video-card">
      <div class="video-head">
        <span>{{ v.titulo }}</span>
        <span style="color:#9ca3af;font-size:12px;">{{ v.duracao }}</span>
      </div>
      <div class="video-box" id="gratisBox_{{ v.id }}">
        <div class="lock-overlay" style="background-image:url('{{ v.thumbnail }}')">
          <div class="lock-inner">
            <button class="btn btn-green" onclick="iniciarDesbloqueioGratis('{{ v.id }}','{{ v.url_video }}')">
              <i class="fa-solid fa-arrow-up-right-from-square"></i> Ver Anúncio e Liberar Vídeo
            </button>
          </div>
        </div>
      </div>
      <div class="video-foot">
        <span><i class="fa-solid fa-eye"></i> {{ v.views }}</span>
        <button class="like-btn" onclick="curtir('gratis','{{ v.id }}',this)"><i class="fa-solid fa-heart"></i> <span>{{ v.likes }}</span></button>
      </div>
    </article>
    {% else %}
      <p style="color:#9ca3af;margin-bottom:16px;">Nenhum vídeo gratuito cadastrado ainda.</p>
    {% endfor %}

    <div class="banner-slot">
      <script async fetchpriority="high" data-cfasync="false" src="https://bicea.org/21/1fd37c2a1d9d1e19537dc1d7d97cdc9b"></script>
      <div id="container-1fd37c2a1d9d1e19537dc1d7d97cdc9b"></div>
      <script>
        atOptions = {
          'key' : '3e1fe799cb19b129dba9470a4e2f2556',
          'format' : 'iframe',
          'height' : 250,
          'width' : 300,
          'params' : {}
        };
      </script>
      <script data-cfasync="false" src="https://bicea.org/22/3e1fe799cb19b129dba9470a4e2f2556"></script>
    </div>

    <section class="hero-vip">
      <div>
        <h2>Quer ver tudo sem anúncio?</h2>
        <p>Comece a partir de R$ 5 (1h) ou escolha semanal, mensal e anual.</p>
      </div>
      <button class="btn btn-green" onclick="abrirModal('modalPlanos')"><i class="fa-solid fa-crown"></i> Assinar VIP por R$ 5</button>
    </section>

    <div class="section-title"><i class="fa-solid fa-crown" style="color:#25d366;"></i> Vídeos Exclusivos VIP</div>
    {% for v in videos_vip %}
    <article class="video-card">
      <div class="video-head">
        <span>{{ v.titulo }}</span>
        <span style="color:#9ca3af;font-size:12px;">{{ v.duracao }} {{ '· ' + v.tamanho if v.tamanho else '' }}</span>
      </div>
      <div class="video-box">
        {% if is_vip %}
          <video src="{{ v.url_video }}" controls controlslist="nodownload" preload="metadata" playsinline onplay="fetch('/incrementar-view/vip/{{ v.id }}',{method:'POST'})"></video>
        {% else %}
          <div class="lock-overlay" style="background-image:url('{{ v.thumbnail }}')">
            <div class="lock-inner">
              <i class="fa-solid fa-lock" style="font-size:32px;color:#25d366;margin-bottom:8px;"></i>
              <p style="font-weight:700;margin-bottom:10px;">Conteúdo VIP bloqueado</p>
              <button class="btn btn-green" onclick="abrirModal('modalPlanos')">Assinar VIP por R$ 5</button>
            </div>
          </div>
        {% endif %}
      </div>
      <div class="video-foot">
        <span><i class="fa-solid fa-eye"></i> {{ v.views }}</span>
        <button class="like-btn" onclick="curtir('vip','{{ v.id }}',this)"><i class="fa-solid fa-heart"></i> <span>{{ v.likes }}</span></button>
      </div>
    </article>
    {% else %}
      <p style="color:#9ca3af;">Nenhum vídeo VIP cadastrado ainda.</p>
    {% endfor %}
  </main>

  <script data-cfasync="false" src="https://afders.org/1/b97f0402af5fa803ef8d137e4050caf4"></script>

  <footer>
    <a href="#" onclick="abrirModal('modalTermos');return false;">Termos de Uso</a>
    <a href="#" onclick="abrirModal('modalPriv');return false;">Privacidade</a>
    <a href="#" onclick="abrirModal('modalSuporte');return false;">Suporte</a>
    <p style="margin-top:8px;">&copy; 2027 FLOW VIP</p>
  </footer>
</div>

<div class="modal" id="modalPlanos">
  <div class="modal-box">
    <button class="close-x" onclick="fecharModal('modalPlanos')">&times;</button>
    <h3>Planos VIP</h3>
    <div id="listaPlanos">
      {% for pid, p in planos.items() %}
      <button class="plan-option" onclick="prepararPlano('{{ pid }}')">
        <div>
          <strong>{{ p.nome }} ({{ p.label }})</strong>
          <small>{{ p.beneficios }}</small>
        </div>
        <span class="plan-price">R$ {{ "%.2f"|format(p.valor) }}</span>
      </button>
      {% endfor %}
    </div>
    <div id="preparandoPlano" class="loader-box" style="display:none;">
      <div class="spinner"></div>
      <p style="font-weight:700;">Preparando plano...</p>
      <small style="color:#9ca3af;">Gerando cobrança Pix segura</small>
    </div>
  </div>
</div>

<div class="modal" id="modalPixVip">
  <div class="modal-box">
    <button class="close-x" onclick="fecharModal('modalPixVip')">&times;</button>
    <h3>Pagamento Pix VIP</h3>
    <p id="pixResumo" style="font-size:14px;margin-bottom:10px;"></p>
    <textarea id="pixCopia" readonly style="width:100%;height:84px;background:#0a0e14;color:#25d366;border:1px solid #2a3648;border-radius:10px;padding:8px;font-size:12px;"></textarea>
    <button class="btn btn-green" style="width:100%;justify-content:center;margin-top:10px;" onclick="copiarPix()">Copiar código Pix</button>
    <p id="pixStatus" style="margin-top:12px;font-size:13px;color:#4ade80;"><i class="fa-solid fa-spinner fa-spin"></i> Aguardando seu pagamento...</p>
  </div>
</div>

<div class="modal" id="modalAuth">
  <div class="modal-box">
    <button class="close-x" onclick="fecharModal('modalAuth')">&times;</button>
    <h3>Criar Conta / Entrar</h3>
    <div style="display:flex;gap:8px;margin-bottom:14px;">
      <button class="btn btn-green" style="flex:1;justify-content:center;" onclick="modoAuth('cad')">Cadastrar</button>
      <button class="btn btn-dark" style="flex:1;justify-content:center;" onclick="modoAuth('login')">Entrar</button>
    </div>
    <form id="formCad" onsubmit="enviarAuth(event,'/auth/cadastrar')">
      <div class="field"><label>Gmail / E-mail</label><input type="email" name="email" required placeholder="voce@gmail.com"></div>
      <div class="field"><label>Nome de usuário</label><input type="text" name="username" required placeholder="seu_usuario"></div>
      <div class="field"><label>Senha (mín. 6 caracteres)</label><input type="password" name="senha" required minlength="6"></div>
      <button class="btn btn-green" style="width:100%;justify-content:center;">Criar Conta</button>
    </form>
    <form id="formLogin" style="display:none;" onsubmit="enviarAuth(event,'/auth/entrar')">
      <div class="field"><label>E-mail ou nome de usuário</label><input type="text" name="identificador" required></div>
      <div class="field"><label>Senha</label><input type="password" name="senha" required></div>
      <button class="btn btn-green" style="width:100%;justify-content:center;">Entrar</button>
    </form>
  </div>
</div>

<div class="modal" id="modalCriador">
  <div class="modal-box">
    <button class="close-x" onclick="fecharModal('modalCriador')">&times;</button>
    <h3>Enviar Vídeo (Criadores)</h3>
    <form onsubmit="enviarCriador(event)">
      <div class="field"><label>Nome</label><input name="nome" required></div>
      <div class="field"><label>Gmail</label><input type="email" name="gmail" required></div>
      <div class="field"><label>Chave Pix</label><input name="chave_pix" required></div>
      <div class="field"><label>Título</label><input name="titulo" required></div>
      <div class="field"><label>Link direto (.mp4)</label><input name="url_video" required placeholder="https://files.catbox.moe/..."></div>
      <div class="field"><label>Valor base (R$)</label><input type="number" step="0.01" min="1" name="preco" value="10.00" required></div>
      <label style="display:flex;gap:8px;font-size:12px;color:#cbd5e1;margin-bottom:12px;">
        <input type="checkbox" name="autorizacao" required> Declaro ser o criador ou ter autorização expressa para publicar este conteúdo.
      </label>
      <button class="btn btn-green" style="width:100%;justify-content:center;">Enviar para Análise</button>
    </form>
  </div>
</div>

<div class="modal" id="modalSuporte">
  <div class="modal-box">
    <button class="close-x" onclick="fecharModal('modalSuporte')">&times;</button>
    <h3>Suporte</h3>
    <form onsubmit="enviarSuporte(event)">
      <div class="field"><label>Nome</label><input name="nome" required></div>
      <div class="field"><label>Gmail</label><input type="email" name="gmail" required></div>
      <div class="field"><label>Mensagem</label><textarea name="mensagem" maxlength="120" required></textarea></div>
      <button class="btn btn-green" style="width:100%;justify-content:center;">Enviar</button>
    </form>
  </div>
</div>

<div class="modal" id="modalTermos">
  <div class="modal-box">
    <button class="close-x" onclick="fecharModal('modalTermos')">&times;</button>
    <h3>Termos de Uso</h3>
    <p style="font-size:13px;color:#cbd5e1;line-height:1.6;">
      1. Plataforma destinada exclusivamente a maiores de 18 anos.<br>
      2. Vídeos gratuitos exigem visualização de anúncio antes da liberação; vídeos VIP exigem assinatura ativa (R$5/1h, R$10/7d, R$35/30d, R$200/365d).<br>
      3. A validade VIP é verificada no servidor; ao expirar, a conta retorna ao modo gratuito.<br>
      4. Criadores só podem enviar conteúdo próprio ou com autorização expressa.
    </p>
  </div>
</div>

<div class="modal" id="modalPriv">
  <div class="modal-box">
    <button class="close-x" onclick="fecharModal('modalPriv')">&times;</button>
    <h3>Privacidade</h3>
    <p style="font-size:13px;color:#cbd5e1;line-height:1.6;">
      Dados de conta e validade VIP ficam no MongoDB com senha criptografada. O streaming de vídeo ocorre diretamente do host externo para o dispositivo do usuário.
    </p>
  </div>
</div>

<div class="toast-box" id="toastBox"></div>

<script>
const AD_UNLOCK = "{{ ad_gratis_unlock }}";
const AD_ENDED = "{{ ad_gratis_ended }}";
const AD_FULLSCREEN = "{{ ad_gratis_fullscreen }}";

let timerPix = null;
let videoPendente = null;
let fallbackUnlockTimer = null;
let toastTimer = null;

function notify(msg, isErro = false) {
  const el = document.getElementById("toastBox");
  el.textContent = msg;
  el.classList.toggle("erro", isErro);
  el.classList.add("show");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 4200);
}

function abrirModal(id) {
  if (id === "modalPlanos") {
    document.getElementById("listaPlanos").style.display = "block";
    document.getElementById("preparandoPlano").style.display = "none";
  }
  document.getElementById(id).classList.add("show");
}

function fecharModal(id) {
  document.getElementById(id).classList.remove("show");
  if (id === "modalPixVip" && timerPix) clearInterval(timerPix);
}

function modoAuth(m) {
  document.getElementById("formCad").style.display = m === "cad" ? "block" : "none";
  document.getElementById("formLogin").style.display = m === "login" ? "block" : "none";
}

async function responderIdade(ok) {
  const r = await fetch("/idade-18", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ maior_18: ok })
  });
  const d = await r.json();
  if (d.ok) {
    document.getElementById("ageGate").remove();
    document.getElementById("siteShell").classList.remove("blur-gate");
    notify("Acesso liberado. Aproveite!");
  } else {
    window.location.href = d.redirect;
  }
}

async function enviarAuth(e, rota) {
  e.preventDefault();
  const r = await fetch(rota, { method: "POST", body: new FormData(e.target) });
  const d = await r.json();
  if (d.sucesso) {
    notify("Conta autenticada! Atualizando...");
    setTimeout(() => location.reload(), 700);
  } else {
    notify(d.erro || "Falha na autenticação.", true);
  }
}

async function sairConta() {
  await fetch("/auth/sair", { method: "POST" });
  notify("Você saiu da conta.");
  setTimeout(() => location.reload(), 600);
}

function renderVideoGratis(videoId, urlVideo) {
  const box = document.getElementById("gratisBox_" + videoId);
  if (!box) return;
  box.innerHTML = `<video src="${urlVideo}" controls controlslist="nodownload" preload="metadata" playsinline autoplay onplay="registrarViewGratis('${videoId}')" onended="aoTerminarGratis()" onloadedmetadata="ligarTelaCheiaGratis(this)"></video>`;
  const vid = box.querySelector("video");
  if (vid) vid.play().catch(() => {});
}

async function iniciarDesbloqueioGratis(videoId, urlVideo) {
  if (fallbackUnlockTimer) clearTimeout(fallbackUnlockTimer);
  videoPendente = { id: videoId, url: urlVideo, liberando: false };

  const r = await fetch(`/iniciar-anuncio-gratis/${videoId}`, { method: "POST" });
  const d = await r.json();
  if (!d.sucesso) {
    videoPendente = null;
    notify(d.erro || "Não foi possível iniciar o desbloqueio.", true);
    return;
  }

  window.open(AD_UNLOCK, "_blank", "noopener,noreferrer");
  fallbackUnlockTimer = setTimeout(() => {
    if (videoPendente && videoPendente.id === videoId) {
      finalizarDesbloqueioGratis();
    }
  }, 2500);
}

async function finalizarDesbloqueioGratis() {
  if (!videoPendente || videoPendente.liberando) return;
  videoPendente.liberando = true;
  if (fallbackUnlockTimer) clearTimeout(fallbackUnlockTimer);
  const atual = videoPendente;

  const r = await fetch(`/confirmar-retorno-gratis/${atual.id}`, { method: "POST" });
  const d = await r.json();
  videoPendente = null;

  if (d.sucesso) {
    renderVideoGratis(atual.id, d.url_video || atual.url);
    notify("Vídeo gratuito liberado!");
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && videoPendente) {
    setTimeout(finalizarDesbloqueioGratis, 350);
  }
});

window.addEventListener("focus", () => {
  if (videoPendente) {
    setTimeout(finalizarDesbloqueioGratis, 450);
  }
});

function registrarViewGratis(id) {
  fetch(`/incrementar-view/gratis/${id}`, { method: "POST" });
}

function aoTerminarGratis() {
  window.open(AD_ENDED, "_blank", "noopener,noreferrer");
}

function ligarTelaCheiaGratis(videoEl) {
  let disparado = false;
  const handler = () => {
    if (document.fullscreenElement && !disparado) {
      disparado = true;
      window.open(AD_FULLSCREEN, "_blank", "noopener,noreferrer");
    }
  };
  videoEl.addEventListener("fullscreenchange", handler);
}

async function prepararPlano(planoId) {
  document.getElementById("listaPlanos").style.display = "none";
  document.getElementById("preparandoPlano").style.display = "block";

  const fd = new FormData();
  fd.append("plano_id", planoId);
  const r = await fetch("/gerar-pix-vip", { method: "POST", body: fd });
  const d = await r.json();

  if (r.status === 401) {
    fecharModal("modalPlanos");
    abrirModal("modalAuth");
    notify(d.erro || "Entre ou crie uma conta para assinar.", true);
    return;
  }
  if (!d.sucesso) {
    fecharModal("modalPlanos");
    notify(d.erro || "Não foi possível gerar o Pix.", true);
    return;
  }

  fecharModal("modalPlanos");
  document.getElementById("pixResumo").textContent = `${d.plano_nome} — R$ ${d.valor}`;
  document.getElementById("pixCopia").value = d.pix_code;
  document.getElementById("pixStatus").innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> Aguardando seu pagamento...';
  abrirModal("modalPixVip");

  if (timerPix) clearInterval(timerPix);
  timerPix = setInterval(async () => {
    const cr = await fetch(`/checar-pagamento-vip/${d.payment_id}`);
    const cd = await cr.json();
    if (cd.aprovado) {
      clearInterval(timerPix);
      document.getElementById("pixStatus").textContent = "Pagamento concluído!";
      notify("Pagamento concluído — seu plano já está ativo, aproveite!");
      setTimeout(() => location.reload(), 1600);
    }
  }, 4000);
}

async function copiarPix() {
  const txt = document.getElementById("pixCopia").value;
  try {
    await navigator.clipboard.writeText(txt);
    notify("Código Pix copiado!");
  } catch {
    notify("Selecione e copie o código Pix manualmente.", true);
  }
}

async function curtir(tipo, id, btn) {
  const r = await fetch(`/curtir-video/${tipo}/${id}`, { method: "POST" });
  const d = await r.json();
  if (d.sucesso) {
    btn.querySelector("span").textContent = d.likes;
    notify("Curtida registrada!");
  } else {
    notify(d.erro || "Erro ao curtir.", true);
  }
}

async function enviarCriador(e) {
  e.preventDefault();
  const r = await fetch("/enviar-video-criador", { method: "POST", body: new FormData(e.target) });
  const d = await r.json();
  if (d.sucesso) {
    e.target.reset();
    fecharModal("modalCriador");
    notify("Vídeo enviado para análise!");
  } else {
    notify(d.erro || "Erro ao enviar.", true);
  }
}

async function enviarSuporte(e) {
  e.preventDefault();
  const r = await fetch("/enviar-suporte", { method: "POST", body: new FormData(e.target) });
  const d = await r.json();
  if (d.sucesso) {
    e.target.reset();
    fecharModal("modalSuporte");
    notify("Mensagem enviada ao suporte!");
  } else {
    notify(d.erro || "Erro ao enviar.", true);
  }
}
</script>
</body>
</html>
"""

LOGIN_HTML = """<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8"><title>Admin Login</title></head>
<body style="background:#0b0d10;color:#fff;display:flex;align-items:center;justify-content:center;height:100vh;font-family:sans-serif;">
<form method="post" style="background:#131820;padding:30px;border-radius:14px;width:320px;">
  <h2 style="color:#25d366;margin-bottom:14px;">Admin</h2>
  {% if erro %}<p style="color:#f87171;margin-bottom:10px;">{{ erro }}</p>{% endif %}
  <input type="password" name="senha" placeholder="Senha" required style="width:100%;padding:10px;margin-bottom:12px;border-radius:8px;border:1px solid #333;background:#0b0d10;color:#fff;">
  <button style="width:100%;padding:10px;background:#25d366;border:none;border-radius:8px;font-weight:700;">Entrar</button>
</form></body></html>"""

DASHBOARD_HTML = """<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8"><title>Painel Admin</title>
<style>body{background:#0b0d10;color:#fff;font-family:sans-serif;max-width:1100px;margin:auto;padding:24px;}table{width:100%;border-collapse:collapse;background:#131820;margin-bottom:24px;}th,td{padding:10px;border-bottom:1px solid #252e3d;text-align:left;font-size:14px;}a{color:#25d366;margin-right:10px;}</style></head>
<body>
  <h1>Painel Admin</h1>
  <p style="margin:12px 0;"><a href="/admin/adicionar">+ Adicionar Vídeo</a> | <a href="/admin/logout" style="color:#f87171;">Sair</a></p>
  <h2>VIPs Ativos (Validados no Servidor)</h2>
  <table><tr><th>Usuário</th><th>E-mail</th><th>Plano</th><th>Expira</th><th>Ação</th></tr>
  {% for u in usuarios_vip %}<tr><td>@{{ u.username }}</td><td>{{ u.email }}</td><td>{{ u.vip_plano }}</td><td>{{ u.exp_fmt }}</td><td><a href="/admin/revogar-vip/{{ u.id }}" style="color:#f87171;">Revogar</a></td></tr>{% endfor %}</table>
  <h2>Assinaturas Aprovadas</h2>
  <table><tr><th>ID</th><th>Usuário</th><th>Plano</th><th>Valor</th></tr>
  {% for a in assinaturas %}<tr><td>{{ a.payment_id }}</td><td>@{{ a.username }}</td><td>{{ a.plano_nome }}</td><td>R$ {{ a.valor }}</td></tr>{% endfor %}</table>
  <h2>Envios de Criadores</h2>
  <table><tr><th>Nome</th><th>Título</th><th>Link</th><th>Preço Final</th></tr>
  {% for e in envios %}<tr><td>{{ e.nome }}</td><td>{{ e.titulo }}</td><td><a href="{{ e.url_video }}" target="_blank">Abrir</a></td><td>R$ {{ e.preco_final }}</td></tr>{% endfor %}</table>
  <h2>Vídeos VIP</h2>
  <table><tr><th>Título</th><th>Duração</th><th>Views</th><th>Likes</th><th>Ação</th></tr>
  {% for v in videos_vip %}<tr><td>{{ v.titulo }}</td><td>{{ v.duracao }}</td><td>{{ v.views }}</td><td>{{ v.likes }}</td><td><a href="/admin/editar/vip/{{ v.id }}">Editar</a><a href="/admin/excluir/vip/{{ v.id }}" style="color:#f87171;">Excluir</a></td></tr>{% endfor %}</table>
  <h2>Vídeos Grátis</h2>
  <table><tr><th>Título</th><th>Duração</th><th>Views</th><th>Likes</th><th>Ação</th></tr>
  {% for v in videos_gratis %}<tr><td>{{ v.titulo }}</td><td>{{ v.duracao }}</td><td>{{ v.views }}</td><td>{{ v.likes }}</td><td><a href="/admin/editar/gratis/{{ v.id }}">Editar</a><a href="/admin/excluir/gratis/{{ v.id }}" style="color:#f87171;">Excluir</a></td></tr>{% endfor %}</table>
</body></html>"""

ADICIONAR_HTML = """<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8"><title>Adicionar Vídeo</title></head>
<body style="background:#0b0d10;color:#fff;font-family:sans-serif;display:flex;justify-content:center;padding:40px;">
<form method="post" style="background:#131820;padding:28px;border-radius:14px;width:420px;">
  <h2 style="color:#25d366;margin-bottom:14px;">Novo Vídeo</h2>
  {% if erro %}<p style="color:#f87171;">{{ erro }}</p>{% endif %}
  <select name="tipo_video" style="width:100%;padding:10px;margin-bottom:10px;"><option value="vip">VIP</option><option value="gratis">Grátis</option></select>
  <input name="titulo" placeholder="Título" required style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="url_video" placeholder="URL direta .mp4" required style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="thumbnail_link" placeholder="URL da capa (opcional)" style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="duracao" placeholder="Duração (ex: 04:20)" style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="tamanho" placeholder="Tamanho (ex: 80 MB)" style="width:100%;padding:10px;margin-bottom:10px;">
  <button style="width:100%;padding:12px;background:#25d366;border:none;border-radius:8px;font-weight:700;">Salvar</button>
</form></body></html>"""

EDITAR_HTML = """<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8"><title>Editar Vídeo</title></head>
<body style="background:#0b0d10;color:#fff;font-family:sans-serif;display:flex;justify-content:center;padding:40px;">
<form method="post" style="background:#131820;padding:28px;border-radius:14px;width:420px;">
  <h2 style="color:#25d366;margin-bottom:14px;">Editar Vídeo</h2>
  {% if erro %}<p style="color:#f87171;">{{ erro }}</p>{% endif %}
  <select name="tipo_video" style="width:100%;padding:10px;margin-bottom:10px;">
    <option value="vip" {% if tipo == 'vip' %}selected{% endif %}>VIP</option>
    <option value="gratis" {% if tipo == 'gratis' %}selected{% endif %}>Grátis</option>
  </select>
  <input name="titulo" value="{{ video.titulo }}" placeholder="Título" required style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="url_video" value="{{ video.url_video }}" placeholder="URL direta .mp4" required style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="thumbnail_link" value="{{ video.thumbnail }}" placeholder="URL da capa" style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="duracao" value="{{ video.duracao }}" placeholder="Duração" style="width:100%;padding:10px;margin-bottom:10px;">
  <input name="tamanho" value="{{ video.tamanho }}" placeholder="Tamanho" style="width:100%;padding:10px;margin-bottom:10px;">
  <input type="number" name="views" value="{{ video.views or 0 }}" placeholder="Views" style="width:100%;padding:10px;margin-bottom:10px;">
  <input type="number" name="likes" value="{{ video.likes or 0 }}" placeholder="Likes" style="width:100%;padding:10px;margin-bottom:10px;">
  <button style="width:100%;padding:12px;background:#25d366;border:none;border-radius:8px;font-weight:700;">Salvar Alterações</button>
  <p style="margin-top:12px;text-align:center;"><a href="/admin" style="color:#9ca3af;">Voltar ao Painel</a></p>
</form></body></html>"""

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 10001)))
