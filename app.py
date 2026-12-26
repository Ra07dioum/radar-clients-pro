import os
import json
import time
import hashlib
import requests
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
SERPER_KEY = os.environ.get("SERPER_API_KEY", "")
CODE_ADMIN_DEBLOCAGE = "APEX35000"
DUREE_ABONNEMENT_JOURS = 30

DB_FILE = "utilisateurs.json"

def charger_users():
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}

def sauvegarder_users(users):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(users, f, indent=2, ensure_ascii=False)

def hash_mdp(mdp):
    return hashlib.sha256(mdp.encode()).hexdigest()

def est_abonne_actif(user):
    return time.time() < user.get("expire_le", 0)

class AuthData(BaseModel):
    nom_boutique: str = ""
    telephone: str
    mot_de_passe: str

class DemandeRecherche(BaseModel):
    telephone: str
    produit: str
    prix: str
    details: str = ""
    ville: str = "Sénégal"
    image_base64: str = ""

class DemandeActivation(BaseModel):
    telephone: str
    code_secret: str

@app.post("/auth")
def inscription_ou_connexion(data: AuthData):
    tel = data.telephone.strip()
    users = charger_users()

    if tel in users:
        if users[tel]["mdp"] != hash_mdp(data.mot_de_passe):
            return {"statut": "ERREUR", "message": "Mot de passe incorrect pour ce numéro."}
        return {
            "statut": "OK",
            "nom_boutique": users[tel]["nom_boutique"],
            "essais_utilises": users[tel]["essais_utilises"],
            "abonne": est_abonne_actif(users[tel])
        }
    else:
        if not data.nom_boutique.strip():
            return {"statut": "ERREUR", "message": "Numéro inconnu. Entrez le nom de votre boutique pour créer votre compte."}
        users[tel] = {
            "nom_boutique": data.nom_boutique.strip(),
            "mdp": hash_mdp(data.mot_de_passe),
            "essais_utilises": 0,
            "expire_le": 0
        }
        sauvegarder_users(users)
        return {
            "statut": "OK",
            "nom_boutique": data.nom_boutique.strip(),
            "essais_utilises": 0,
            "abonne": False
        }

def analyser_article_avec_photo(produit, prix, details, image_base64):
    url = f"https://googleapis.com{GEMINI_KEY}"
    prompt = f"""
    Un vendeur met en vente cet article :
    - Nom : {produit}
    - Prix : {prix} FCFA
    - Détails : {details}

    Analyse l'image (si fournie) et les infos, puis donne-moi uniquement 2 expressions de recherche courtes (2 à 4 mots max) qu'un vrai acheteur écrirait sur les réseaux sociaux pour acheter ce même article, séparées par une virgule.
    Exemple : sac à main cuir noir, sac bandoulière femme
    Ne mets aucun autre texte.
    """
    parts = [{"text": prompt}]
    if image_base64 and "," in image_base64:
        header, b64_data = image_base64.split(",", 1)
        mime = header.split(":")[1].split(";")[0] if ":" in header else "image/jpeg"
        parts.append({"inline_data": {"mime_type": mime, "data": b64_data}})

    r = requests.post(url, json={"contents": [{"parts": parts}]})
    if r.status_code == 200:
        texte = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        mots = [m.strip() for m in texte.split(",") if m.strip()]
        if mots:
            return mots[:2]
    return [produit]

@app.post("/rechercher")
def rechercher_clients(data: DemandeRecherche):
    tel = data.telephone.strip()
    users = charger_users()

    if tel not in users:
        return {"statut": "ERREUR", "message": "Veuillez vous connecter d'abord."}

    user = users[tel]
    abonne = est_abonne_actif(user)

    if user["essais_utilises"] >= 1 and not abonne:
        return {
            "statut": "BLOQUE",
            "message": "Essai gratuit terminé. Activez l'abonnement à 35 000 FCFA / mois."
        }

    limite_clients = 15 if abonne else 6
    mots_cles = analyser_article_avec_photo(data.produit, data.prix, data.details, data.image_base64)

    headers = {"X-API-KEY": SERPER_KEY, "Content-Type": "application/json"}
    bruts = []
    liens_vus = set()

    for mc in mots_cles:
        requete = f'("je cherche" OR "qui vend" OR "où acheter" OR "besoin de" OR "prix") "{mc}" {data.ville}'
        payload = {"q": requete, "gl": "sn", "hl": "fr", "tbs": "qdr:w", "num": 10}
        r = requests.post("https://serper.dev", headers=headers, json=payload)
        if r.status_code == 200:
            for item in r.json().get("organic", []):
                lien = item.get("link")
                if lien and lien not in liens_vus:
                    liens_vus.add(lien)
                    bruts.append(item)

    clients_trouves = []
    url_gemini = f"https://googleapis.com{GEMINI_KEY}"
    
    for item in bruts:
        if len(clients_trouves) >= limite_clients:
            break
        prompt = f"""
        Le vendeur ({user['nom_boutique']}) vend : "{data.produit}" au prix de {data.prix} FCFA ({data.details}).
        Voici un message trouvé en ligne :
        Titre : {item.get('title')}
        Extrait : {item.get('snippet')}

        1. L'auteur est-il un VRAI ACHETEUR qui cherche ce produit (et NON un concurrent qui vend) ?
        2. Si OUI, rédige uniquement un message court et convaincant prêt à être envoyé par le vendeur (mentionnant le prix de {data.prix} FCFA et la disponibilité).
        3. Si NON, réponds uniquement : NON
        """
        rg = requests.post(url_gemini, json={"contents": [{"parts": [{"text": prompt}]}]})
        if rg.status_code == 200:
            rep = rg.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            if not rep.upper().startswith("NON"):
                clients_trouves.append({
                    "titre": item.get("title"),
                    "besoin": item.get("snippet"),
                    "lien": item.get("link"),
                    "message_ia": rep
                })

    if len(clients_trouves) > 0:
        user["essais_utilises"] += 1
        sauvegarder_users(users)

    jours_restants = max(0, int((user.get("expire_le", 0) - time.time()) / 86400)) if abonne else 0

    return {
        "statut": "SUCCES",
        "essai_gratuit": not abonne,
        "jours_restants": jours_restants,
        "clients": clients_trouves
    }

@app.post("/activer")
def activer_compte(data: DemandeActivation):
    if data.code_secret != CODE_ADMIN_DEBLOCAGE:
        return {"statut": "ERREUR", "message": "Code d'activation invalide."}
    
    users = charger_users()
    tel = data.telephone.strip()
    if tel in users:
        users[tel]["expire_le"] = time.time() + (DUREE_ABONNEMENT_JOURS * 86400)
        sauvegarder_users(users)
        return {"statut": "ACTIVE", "message": "Abonnement 30 jours (35 000 FCFA) activé !"}
    return {"statut": "ERREUR", "message": "Compte introuvable."}

