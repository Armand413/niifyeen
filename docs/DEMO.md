# Démonstration « enfant perdu » (3 minutes devant le jury)

Scénario : pendant un festival, une maman signale que son fils de six ans a disparu dans la foule. Un opérateur désigne l'enfant
comme cible à partir d'une photo, NiifYéén le suit d'une caméra à l'autre, et l'agent le plus proche reçoit l'alerte sur son
téléphone. Le scénario montre aussi les garde-fous : motif obligatoire, durée limitée, validation par un second opérateur,
journal d'audit.

> **Consentement.** L'« enfant » est joué par un membre de l'équipe (adulte, volontaire). N'utilisez la photo d'aucune autre
> personne, et prévenez les personnes qui passeraient devant les caméras pendant la démonstration.

## Matériel

| Élément | Rôle |
| --- | --- |
| Ordinateur 1 (serveur) | NiifYéén, écran projeté. Sa webcam = caméra « Entrée » |
| Ordinateur 2 (ou un 2e téléphone avec une appli webcam IP) | Caméra « Grand Marché », lancée avec `tools/camera_server.py` |
| Téléphone Android | Application NiifYéén Alertes, connectée à l'autorité « Poste de police du festival » |
| Point d'accès Wi-Fi dédié (partage de connexion d'un téléphone) | Ne pas dépendre du Wi-Fi de la salle |
| Photo de l'« enfant » | 2 ou 3 photos du volontaire, visage bien visible |

## La veille : préparation (30 min)

1. **Serveur** : lancer avec la validation à deux activée, pour pouvoir la montrer :
   ```powershell
   $env:NIIFYEEN_TARGET_VALIDATION = "1"
   .\lancer.ps1
   ```
2. **Comptes** : ouvrir <http://127.0.0.1:8000>, créer l'administrateur (`faisal`), puis dans **Comptes et journal** un
   opérateur (`awa`, un de vos camarades). Garder deux navigateurs ouverts : Chrome connecté en `faisal`, Firefox (ou une
   fenêtre de navigation privée) connecté en `awa`.
3. **Caméras** : page **Gestion des caméras**. Webcam du serveur → « Entrée » ; flux de l'ordinateur 2 → « Grand Marché ».
   Les placer sur la **Carte** à deux endroits éloignés.
4. **Autorité** : page **Autorités**, créer « Poste de police du festival », lui rattacher la caméra « Grand Marché », cocher
   « Ouvrir la boîte de réception aux téléphones du réseau local », copier le lien et le coller dans l'application Android.
   Envoyer un message d'essai : le téléphone doit sonner.
5. **Répétition** : faire tout le scénario ci-dessous **au moins trois fois**, chronomètre en main.
6. **Vidéo de secours** : enregistrer l'écran pendant une répétition réussie (Win + G sous Windows) et filmer le téléphone qui
   sonne. Si quelque chose casse le jour J, on passe la vidéo sans perdre de temps.
7. Vider le journal de répétition n'est pas possible (c'est voulu) : faire la démonstration finale sur une **base neuve**
   (renommer `niifyeen.db`, recréer comptes, caméras et autorité), pour que le journal ne montre que la démonstration.

## Le jour J : déroulé minute par minute

| Temps | À l'écran | Ce que dit l'orateur |
| --- | --- | --- |
| 0:00 | Rien (ou la mosaïque des caméras) | L'histoire de la maman au festival. Pas de technique. |
| 0:20 | `faisal` ouvre **Cibles et personnes**, envoie les photos de l'enfant, écrit le motif : « Enfant de 6 ans signalé perdu par sa mère à l'entrée du festival, 14 h 10 », durée 2 heures | « Pas de cible sans motif écrit, et pas de suivi illimité : dans deux heures, la cible disparaît d'elle-même. » |
| 0:45 | La cible apparaît « En attente de validation » | « Une personne seule ne peut pas lancer une recherche. » |
| 0:55 | `awa` (autre navigateur) clique **Valider** | « Un second opérateur valide. À partir de maintenant seulement, les caméras cherchent l'enfant. » |
| 1:05 | Le volontaire passe devant la caméra « Entrée », puis va devant « Grand Marché » | « Il est repéré à l'entrée… puis au Grand Marché. » |
| 1:25 | **Carte** : trajet Entrée → Grand Marché | « On voit son trajet en direct. » |
| 1:35 | Le **téléphone sonne** : alerte avec la photo prise par la caméra | Montrer le téléphone au jury. « L'agent le plus proche reçoit l'alerte, avec la photo de l'instant, sur une liaison chiffrée. » |
| 1:50 | L'agent appuie sur **Pris en charge** | « L'humain décide toujours. » |
| 2:00 | `faisal` ouvre **Comptes et journal** : désignation et validation, avec noms, heures et motif (l'envoi à l'autorité est dans le journal de la page **Autorités**) | « Chaque action est tracée : qui, quand, pourquoi. C'est ce que nous présenterons à l'ARCOD. » |
| 2:20 | Retour aux diapositives | Souveraineté, équipe IA + cybersécurité, demande de pilote. |

## Si quelque chose ne marche pas

- **La cible n'est pas reconnue** : rapprocher le volontaire de la caméra, face à elle, bonne lumière. Les seuils ne sont pas
  calibrés : le dire franchement, c'est l'objet du pilote demandé.
- **Le téléphone ne sonne pas** : vérifier qu'il est sur le même Wi-Fi ; sinon montrer la boîte de réception dans un
  navigateur (même lien). Si rien ne marche : vidéo de secours.
- **Le navigateur affiche « connexion non sécurisée » sur la boîte de réception** : c'est le certificat propre au poste. En
  parler comme d'un choix (aucune dépendance à une autorité de certification étrangère, empreinte vérifiée par l'application).
- **Le serveur a redémarré** : tout le monde est déconnecté (sessions en mémoire). Se reconnecter dans les deux navigateurs.

## Ce qu'il ne faut pas faire

- Utiliser la photo d'une vraie personne non volontaire, ou d'un vrai enfant.
- Annoncer une précision chiffrée : le système n'a pas été évalué sur de vraies caméras.
- Critiquer le dispositif de vidéoprotection national : on le **complète**.
