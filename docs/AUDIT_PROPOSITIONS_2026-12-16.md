# Audit et propositions d’amélioration — job_pilot

**Date :** 16 décembre 2026
**Périmètre :** revue statique du tableau Streamlit, du stockage cloud et du workflow. Aucun test ni contrôle de déploiement exécuté pendant cette revue. Le complément UX est une revue statique des gabarits et flux; aucun contrôle visuel en navigateur n’a été réalisé.

## Synthèse

Job Pilot stocke des données particulièrement sensibles : profil, CV, candidatures et échanges liés à la recherche d’emploi. Les snapshots cloud sont chiffrés et l’application protège plusieurs opérations Web. Le point le plus important dépend du déploiement : le mot de passe Streamlit est facultatif dans le code.

## Priorités

### P1 — Fermer l’accès en mode hébergé si l’authentification manque

[`gate()`](../app/web/streamlit_app.py#L157) laisse passer si `JOB_PILOT_APP_PASSWORD` n’est pas défini. Cela ne démontre pas que l’instance actuelle est publique : la documentation du workflow décrit un dépôt privé et l’hébergeur peut imposer sa propre authentification. Mais si l’application est accessible sans cette barrière amont, les dossiers personnels pourraient être consultés.

**Mise en œuvre proposée :** séparer explicitement mode local et mode hébergé ; en mode hébergé, échouer au démarrage sans OIDC/authentification de plateforme ou secret obligatoire. Vérifier l’expiration de session, la limitation des tentatives et que les URLs de snapshots ne sont pas publiées.

### P1 — Formaliser les données envoyées aux fournisseurs de modèle

Le profil et le contenu des offres servent à la rédaction et à la notation. Cartographier pour chaque agent les champs envoyés, le fournisseur, le but et la durée de conservation. Réduire les identifiants directs lorsqu’ils ne sont pas nécessaires ; fournir une procédure d’export et de suppression des snapshots, et documenter rotation/restauration de la clé Fernet.

### P2 — Rendre le workflow reproductible et maîtriser ses secrets

Le workflow planifié installe les dépendances à partir de plages de versions et référence des actions par tags. Ajouter lockfile avec empreintes ; épingler les actions tierces à leurs SHA et réexaminer leurs permissions. Le job publie un artefact de synthèse prévu pour ne contenir que des nombres : maintenir ce contrat et vérifier qu’aucun nom, email, CV ou texte d’offre ne peut s’y glisser.

### P2 — Vérifier les horloges des tâches planifiées

Les commentaires du workflow associent des horaires cron à l’heure de Paris. Les tâches cron GitHub utilisent UTC ; documenter ce fait et contrôler le changement saisonnier d’heure pour éviter des attentes erronées.

## job_pilot — audit complémentaire de l’interface

**Niveau de preuve :** revue statique du tableau quotidien, des pages d’offre et de configuration Streamlit; pas de test d’usage.

- **P1 — Protéger la frontière entre brouillon et candidature envoyée.** Sur chaque action, indiquer ce qui sera généré, ce que l’utilisateur doit relire et ce qui n’est pas envoyé automatiquement. Sur « Marquer envoyée », confirmer l’offre et la date; ne pas confondre préparation d’un dossier et transmission à l’employeur ([page offre](../app/web/streamlit_app.py#L465)).
- **P1 — Exposer l’usage des données avant import.** À côté de l’import CV, garder visible ce qui est masqué, ce qui part au fournisseur et ce qui est sauvegardé/synchronisé. Fournir l’export et la suppression dans un parcours compréhensible; ne pas mettre CV, téléphone ou email dans les compteurs d’accueil ([configuration](../app/web/streamlit_app.py#L875)).
- **P2 — Réduire la densité de l’accueil.** Les indicateurs, quatre actions, candidatures, alertes et offres se côtoient. Placer les urgences et « ouvrir la prochaine » en premier, replier le reste, conserver le lien direct alert→offre ([accueil](../app/web/streamlit_app.py#L370)).
- **P2 — Rendre la compatibilité explicable.** À côté du score, conserver critères satisfaits/manquants, version du profil et raison du score dans le même ordre de lecture; garder les grands détails repliés ([page offre](../app/web/streamlit_app.py#L465)).

**Références :** [GOV.UK, résumé d’erreurs et correction](https://design-system.service.gov.uk/components/error-summary/), [WCAG 2.2, prévention des erreurs et données](https://www.w3.org/TR/WCAG22/#error-prevention-legal-financial-data).

## Points forts à préserver

- Snapshots chiffrés avant stockage cloud.
- Protection contre traversal et liens symboliques dans l’extraction.
- Workflow qui annonce ne pas envoyer de candidatures au nom de l’utilisateur.

## Sources de référence

- [OWASP Top 10 for Agentic Applications 2026](https://genai.owasp.org/top-10-for-agentic-applications-2026/) — protection des informations sensibles et identité/permissions.
- [OWASP ASVS 5.0](https://asvs.owasp.org/downloads/) — authentification, sessions et contrôle d’accès vérifiables.
- [GitHub — sécurité des workflows](https://docs.github.com/en/enterprise-cloud%40latest/code-security/tutorials/secure-your-organization/protect-against-threats) — actions épinglées et permissions minimales.
- [NIST SSDF 1.1](https://csrc.nist.gov/Pubs/sp/800/218/Final) — chaîne de dépendances et de livraison.

## Vérification de l’interface — 16 décembre 2026

- Revue statique de la page Streamlit; pas de capture navigateur dans cette passe. Le produit indique que rien n’est envoyé automatiquement et que « marqué envoyé » est une action manuelle : garder ce rappel au moment de cette action.
- Séparer visuellement brouillon généré, dossier prêt et candidature réellement envoyée; placer les tâches urgentes au-dessus des métriques et protéger les données personnelles dans le tableau de bord.
- Agent Reach n’a pas trouvé de vidéo vérifiable de cette application; les tutoriels JobCopilot/AIApply concernent des produits concurrents.

