---
name: quorum
description: Convoque un quorum de LLMs frontière (Gemini 4, Codex/GPT, Mistral, Opus, DeepSeek, GLM, Kimi, Qwen, Grok, MiniMax) sur une question méthodologique ou architecturale difficile, et produit une synthèse en 4 couches (convergences, divergences, draft, verbatim) pour le jugement humain. À utiliser quand la question a un espace de cadrages large et qu'un angle mort coûterait cher — pas pour du code-trivial ou des lookups factuels.
---

# Quorum — quand l'utiliser

**Convoque** quand :
- La question est à haute entropie (plusieurs cadrages valides existent)
- Le coût d'un angle mort est élevé (archi, méthodo, décision stratégique)
- Un avis mono-modèle a été obtenu et tu soupçonnes un angle manqué

**N'invoque pas** pour :
- Du code-trivial (faible entropie, une bonne réponse)
- Des lookups factuels rapides
- Quand tu as besoin d'une action, pas d'un panorama

# Invocation

1. Rédiger la question dans un fichier :
   ```
   echo "<la question>" > /tmp/q.txt
   ```

2. **Question-audit pré-launch** (cf. section dédiée ci-dessous). Étape obligatoire avant de tirer.

3. Lancer le quorum :
   ```
   ~/.claude/skills/quorum/quorum.sh /tmp/q.txt
   ```
   Par défaut, la lineup vient de `models.yaml` (`defaults.contributors` : `gemini`, `codex`, `mistral`, `opus`, `deepseek`, `glm`, `kimi`, `qwen`, `grok`, `minimax`). Le slot `gemini` cible `gemini-4-argon` avec fallback automatique et tracé vers `gemini-3.8-flash` en cas de quota épuisé.
   (Crée un workdir `history/<run-id>/` avec `question.txt`, `question-audit.md`, `run.json`, `outcome.md`, `raw/<label>.txt` et `statuses/<label>.status` pour chaque modèle sélectionné.)

   Variante explicite :
   ```
   ~/.claude/skills/quorum/quorum.sh /tmp/q.txt /tmp/quorum-explicit
   ```

   Sélection manuelle des modèles :
   ```
   ~/.claude/skills/quorum/quorum.sh --models gemini,codex,mistral,kimi,qwen,grok,minimax /tmp/q.txt
   # Alias additionnels disponibles : openai, gpt-6.1-sol, gpt-6-sol, gpt-5.5, gemini-4-argon, gemini-3.8-flash, kimi-k3, zai-glm-latest (ou zai-glm), mistral-large-4, mistral-large-latest
   ```

   Profil manuel `panel` (même round aveugle, avec scaffold de concordance) :
   ```
   ~/.claude/skills/quorum/quorum.sh --profile panel /tmp/q.txt
   ```

4. Lire les sorties.

   Note environnement : si le runner est lancé depuis un agent sandboxé et que les sorties brutes indiquent
   un échec d'environnement (`Read-only file system`, `Connection error`, `fetch failed`), ne pas compter ce
   run comme donnée de calibration. Relancer le même quorum hors sandbox / avec approbation d'accès réseau et
   filesystem normal.

5. Optionnellement créer un scaffold de concordance, puis produire la **synthèse en 4 couches** (cf. ci-dessous) :
   ```
   python3 ~/.claude/skills/quorum/quorum.py judge <history/run-id>
   ```
   Le scaffold cite les sorties brutes mais ne produit pas de verdict ni de réponse finale.

6. Après usage réel, renseigner `outcome.md`, puis ajouter l'évaluation humaine au ledger local :
   ```
   python3 ~/.claude/skills/quorum/quorum.py eval <history/run-id>
   ```
   Cette étape alimente `calibration/ledger.jsonl` depuis l'outcome humain ; elle ne lance aucun juge et ne calcule aucun score.

# Question-audit pré-launch (étape obligatoire)

Avant de tirer le quorum, le synthétiseur (rédacteur de la question) vérifie la question contre la **source autoritaire du projet** — dossier de design, spec, mémoires reference-type. Coût : ~30s. Coût d'une question mal cadrée : 3 API calls + temps de synthèse + l'utilisateur lit une réponse à la mauvaise question.

**Checklist (passer chaque item explicitement, ne pas zapper) :**

1. **Mots porteurs vérifiés vs projetés.** Chaque terme désignant une forme, fonction ou composant ("support", "connecteur", "patch", "module", "boost", etc.) a-t-il une source autoritaire qui confirme son sens dans ce projet, ou est-ce que je l'ai projeté depuis mes priors ? Pour chaque projection détectée, ouvrir la source et vérifier — pas se fier au sens "évident".

2. **Hypothèses implicites contre source autoritaire.** Quelles hypothèses la question fait-elle sans les énoncer (forme, dimension, contrainte, environnement) ? Pour chacune, vérifier qu'elle est compatible avec le spec/dossier. Cas typique d'erreur : présupposer une géométrie ou un mode d'usage non confirmé.

3. **Cadrage permet-il le reframe ?** Le quorum doit pouvoir remettre en cause les fondements de la question, pas seulement raffiner à l'intérieur. **Inclure systématiquement** une question type *"y a-t-il une hypothèse implicite à remettre en cause dans notre formulation ?"* — sans cette pression, les contributeurs frais répondent dans le cadre fourni et baked-in présupposés passent.

4. **Termes techniques imprécis.** Pour tout terme dont je ne suis pas 100% sûr du sens dans le projet, consulter la doc avant de présumer. Mieux : citer le doc-source dans la question pour que les contributeurs aient le contexte.

5. **Statut épistémique des "contraintes adjacentes" / conclusions amont.** *Distinguer obligatoirement* : (a) **fait mesuré dans la spec** (composant choisi, dimension figée, contrainte certifiée) ; (b) **conclusion quorum tentative** (résultat d'une consultation précédente, prédiction non-validée empiriquement, hypothèse de travail) ; (c) **convention de projet à challenger** (choix par défaut, valeur cible préliminaire). Le statut (b) et (c) doivent être **explicitement présentés comme ouverts** dans le cadrage, jamais comme prémisse établie. Phrasing recommandé : *"X est en cours d'évaluation, ne pas présupposer sa résolution"* — pas *"X a été établi par quorum précédent"*. Cas d'école : injecter une conclusion non-validée d'une question Q1 comme prémisse fermée dans le cadrage d'une question Q6 a contaminé 3/9 réponses biaisées, dont un contributeur de Round 2 qui a construit une défense entière sur la prémisse non-validée. La passe corrigée (cadrage neutre) a éliminé la contamination proprement.

6. **Formules à double interprétation interdites.** Une phrase comme *"X quitte le module A via Y dans le module B"* mélange "migration" et "remplacement par Y" — deux affirmations distinctes. Les contributeurs vont projeter l'une ou l'autre, et la cascade de contamination devient imprévisible (ex. *"sans étage de régulation dans le module A"* lu comme "aucune régulation dans le système"). Formuler en propositions disjointes et précises.

**Cas d'arrêt :** si une hypothèse non-vérifiée est détectée → **ne pas tirer**. Reformuler. Re-auditer. Mieux vaut 5 minutes de plus à cadrer qu'un quorum à refaire.

**Référence empirique :** 2026-05-16, une question de conception matérielle a été cadrée en prêtant à un composant un mode d'usage suggéré par son nom, alors qu'une ligne de la spécification générale excluait explicitement ce mode d'usage. Le quorum a répondu de bout en bout à la mauvaise question.

# Synthèse en 4 couches

Présenter dans cet ordre, chaque couche indépendante :

### 1. Convergences (~20s de lecture)
Ce sur quoi la lineup sélectionnée s'accorde. Bullets courtes. **Une convergence est une hypothèse partagée, pas une preuve** : les modèles se trompent sur les mêmes questions, donc compter les têtes surestime l'évidence. Chaque bullet porte trois choses :

1. **Le poids réel en avis effectifs**, pas « k/k ». Formule : `n_eff = k / (1 + (k−1)·φ̄)`, où φ̄ est la corrélation moyenne des erreurs entre contributeurs. Tant que φ̄ n'est pas mesuré pour notre lineup, prendre **φ̄ = 0,4** (mesures publiées : 0,41 sur 6 petits modèles ouverts de 5 éditeurs ; ~2 avis effectifs pour 9 juges frontière de 7 familles ; les modèles plus précis sont *plus* corrélés, pas moins). Barème à φ̄ = 0,4 :

   | contributeurs d'accord | 2 | 3 | 4 | 5 | 6 | 8 | 10 | plafond |
   |---|---|---|---|---|---|---|---|---|
   | avis effectifs | 1,4 | 1,7 | 1,8 | 1,9 | 2,0 | 2,1 | 2,2 | 2,5 |

   Écrire par ex. *« 4/5 d'accord, ≈ 1,8 avis effectifs »*. Ne compter dans k que les positions tenues au **round 1 aveugle** : un contributeur qui rejoint une position après concession au round 2 n'ajoute pas d'avis indépendant.
2. **Le test de réfutation le moins cher** : le calcul, le `grep`, la lecture de code, le run ou l'expérience qui rendrait la convergence fausse s'il échouait. Si aucun test n'existe, l'écrire : *« non testable, reste hypothèse »*.
3. **Son statut** : `convergence d'avis` par défaut ; `vérifiée` seulement après que le synthétiseur a refait lui-même la dérivation indépendante (calcul refait, citation de code confirmée dans le dépôt) ou que le test a passé. Le statut `vérifiée` vient du test, jamais du nombre de contributeurs.

**Unanimité = alerte, pas certitude.** Une lineup unanime signale aussi un angle mort commun possible. Ordre de grandeur mesuré : 6 modèles unanimes avaient tort 5,8 % du temps, contre 0,008 % si leurs erreurs avaient été indépendantes. Une unanimité sur une prémisse du cadrage mérite donc d'être retournée en question explicite au round 2 ou testée, pas actée.

### 2. Divergences clés (~1-2min)
2-4 clivages substantifs. Pour chacun : qui dit quoi, pourquoi ils divergent, ce qui est en jeu.

### 3. Draft de synthèse (~30s)
Lecture opiniâtre du synthétiseur, marquée **« draft, audit-moi »**. Distille ce qu'ils pointent collectivement, avec marqueurs de confiance (certain / plausible / inféré). Chaque claim non-trivial cite son contributeur source ou se marque "inférence synthétiseur". **`certain` exige une vérification** (statut `vérifiée` de la couche 1, ou fait mesuré de la spec) : une convergence d'avis, même unanime, plafonne à `plausible`.

### 4. Verbatim (déroulable)
Chemins vers les fichiers bruts. 1-2 phrases signature par contributeur pour spot-check.

# Round 2 — débat (optionnel)

Round 1 (`quorum.sh`) reste **aveugle et isolé** — c'est le réservoir de diversité, non négociable. Un round 2 de débat se lance ensuite avec `quorum-round.sh <round_dir>`, qui fan-out un fichier `<name>.prompt.txt` par contributeur (composé par le synthétiseur) vers le même CLI qu'au round 1. Le runner est **topology-agnostic** : la topologie vit dans la façon de composer les prompts.

**Deux topologies (les deux gardées, à choisir selon la question) :**

- **`cross-exam` (médié, défaut)** — chaque contributeur reçoit UNIQUEMENT l'affirmation adverse qui touche SA position, anonymisée, claim-only, sans le raisonnement du pair. Force une re-dérivation sans contamination de cadrage. Le synthétiseur route ; les pairs ne se lisent jamais.
- **`mesh` (peer-addressable)** — chaque contributeur reçoit les réponses COMPLÈTES nommées des autres et peut s'adresser à eux (`@nom`). Génère des coalitions et des divergences fines, mais introduit de l'absorption de cadrage (cf. finding ci-dessous).

**Finding empirique (dry-run 2026-05-21, méta-design) :** ni l'un ni l'autre n'a fait *collapse* la diversité vers une position unique — la crainte du débat-comme-groupthink ne s'est PAS matérialisée. À la place :
- `cross-exam` : faible contamination, **affine les divergences existantes**, les modèles poussent en retour (Codex a refusé la médiation-synthétiseur-seul). Mais rate les divergences nouvelles qui exigent le contexte complet du pair.
- `mesh` : a **fait émerger 2 divergences neuves** invisibles au round 1 ET au cross-exam (Gemini+DeepSeek attaquent indépendamment la clause « ≥1 accord minimum » de Codex → *« le dissensus doit rester pur, il s'archive »* ; clash rôles-tournants DeepSeek vs rôles-natifs Gemini). Mais anchoring observé : Gemini a repris le cadrage de Codex (« théâtre d'ombres ») sans re-dériver.

→ **Règle :** la divergence ne meurt pas, elle *migre* du grossier (faut-il des rôles ?) vers le fin (fixes/émergents/tournants ? faut-il un accord minimum ?). C'est productif. Défaut `cross-exam` pour les questions sensibles à la contamination ; `mesh` quand on veut le maximum de génération de divergences et qu'on peut détecter l'anchoring à la synthèse.

**Réplication 2026-05-21 (question NON auto-référentielle).** Sur une question technique **basse-entropie** (round 1 a fortement convergé), le test devient *consensus-comme-vérité* plutôt que collapse-de-diversité. Résultat : aucune des deux topologies n'a durci le consensus en groupthink — le débat l'a *stress-testé* et affiné. Même migration grossier→fin : trois variantes de « ajouter une marge » se sont scindées sous confrontation en un vrai fork architectural qu'aucun n'avait nommé au round 1 (zéro-interférence vs inhibition active vs gate à marge discriminante). cross-exam → positions individuelles plus nettes (+ Gemini a concédé en bloc à un steelman = signal sycophancy à surveiller) ; mesh → structure de coalitions + fork rendu lisible. Le mécanisme généralise hors du cas méta-design.

**Backend (deux options, même contrat de prompt-files) :**
- **`cli` (défaut)** — one-shot CLI re-invocation (`quorum.py round <round_dir>`), pas de mémoire inter-rounds (chaque agent relit le contexte à froid). Lit directement `models.yaml`.
- **`coms-net` (câblé 2026-06-02)** — agents `pi --provider` **persistants** sur le hub de disler (`coms_net_send`/`await`), donc **mémoire inter-rounds** : chaque node garde son raisonnement de round 1 entre appels `round` successifs. Activé par `QUORUM_BACKEND=coms-net ~/.claude/skills/quorum/quorum-round.sh <round_dir>` — ça monte le hub tout seul puis délègue à `quorum-coms-net.sh round`, qui consomme les **mêmes** `<name>.prompt.txt` (la composition cross-exam/mesh du synthétiseur porte telle quelle). Vérifié end-to-end (deepseek + gemini, rc=0, ~12s/node). Nodes laissés UP entre rounds ; `quorum-coms-net.sh down` pour arrêter. Détail d'implé : les nodes s'enregistrent sous des auto-IDs (`agent-XXXX`, pi-core mange `--name`), donc le routage joint **par modèle** (`resolve_by_model`) ; lineup canonique `gemini`=google/gemini-3.8-flash, `codex`=openai-codex/gpt-5.5, `deepseek`=deepseek/deepseek-flash, `mistral`=mistral/mistral-large-4, `glm`=mistral/zai-glm-latest, overridable via `QUORUM_CONTRIB_<label>`. À utiliser quand les relectures à froid perdent quelque chose (débats multi-rounds où le raisonnement accumulé compte).

**5e couche de synthèse après un round 2 : « ce qui a bougé ».** Quelles positions ont shifté sous pression, lesquelles ont tenu. Une divergence qui *survit* à la cross-critique est plus forte, pas à moyenner. Ne JAMAIS transformer le round 2 en vote.

**Gotchas runner :** tous les contributeurs disposent de leur harnais d'inspection de fichiers et de Git en **lecture seule** (`tool_policy: repo_tools`) encapsulé dans `bwrap` (nouvelle session sans accès au terminal ; système de fichiers en lecture seule ; homes, `/run`, `/var/log`, `/var/tmp`, `/media`, `/mnt` et sockets masqués ; les contributeurs lisent un instantané en lecture seule du projet, sans fichiers ignorés par git ni fichiers secrets (`.env`, clés…, suivis ou non), avec un dossier git fantôme à la config minimale ; refus si le projet ne peut pas être inspecté ; `run_dir`, `history/`, `calibration/`, mémoires d'agents et chemins de secrets masqués ; dossier agent jetable ne contenant que le credential du CLI (token rafraîchi recopié seulement s'il s'agit du même compte) ; environnement en liste blanche ; plus `GIT_OPTIONAL_LOCKS=0`) : `pi --tools read,grep,find,ls,git --no-mcp --no-extensions --extension {quorum_root}/git-readonly.ts --no-skills --no-context-files`, `codex exec -s read-only --skip-git-repo-check` (gabarit de `models.yaml` ; sous `bwrap`, quorum.py le réécrit volontairement en `-s danger-full-access`, car le sandbox de Codex ne peut pas s'imbriquer sous la restriction AppArmor userns d'Ubuntu 24.04+ : c'est le `bwrap` externe qui fait frontière, et Codex y garde un shell arbitraire avec réseau, `/tmp` inscriptible et son seul token OpenAI ; `-s read-only` ne s'applique tel quel qu'avec `QUORUM_DISABLE_BWRAP=1`), et `claude --safe-mode --tools Read,Grep,Glob,Bash --allowedTools Read Grep Glob "Bash(git status:*)" "Bash(git log:*)" "Bash(git diff:*)" "Bash(git show:*)" "Bash(git blame:*)" "Bash(git rev-parse:*)" "Bash(git ls-files:*)" --permission-prompts none --disable-slash-commands --no-session-persistence`. `codex exec` imprime parfois la réponse deux fois (in-stream puis en fin) — dédup à la lecture.

## Live coms-net mesh — `quorum-coms-net.sh` (2026-05-21, PROUVÉ)

Substrat réel (vs les `.prompt.txt` one-shot de `quorum-round.sh`) : hub Bun de disler + nodes pi persistants en **tmux** (PTY obligatoire) + extension coms-net portée au scope `@earendil-works`. Bring-up via `quorum-coms-net-up.sh up`. Prérequis : Node≥22, tmux, scope @earendil, **`--no-extensions`** (sinon toute extension de routage globalement installée pourrait intercepter `before_agent_start` et rediriger les requêtes vers un modèle unique ; le driver force `--no-extensions`, vérifier `[Extensions] coms-net.ts` seul). Lineup par défaut : deepseek-flash, gemini-4-argon, gpt-6.1-sol (openai-codex), mistral-large-4, zai-glm-latest, kimi-k3.1-pro, qwen3.8-max-0902, grok-4.7, minimax-m3. Les deux topologies sont disponibles (flag de commande) :

- **`orchestrated <qfile>`** — CE script route les prompts de round vers chaque node et collecte les réponses (sender pi `--print` éphémère bon marché). Les nodes restent up entre rounds → **mémoire inter-rounds** (chaque node garde son raisonnement de round 1). Contrôleur au-dessus des pairs. TESTÉ : fan-out cross-modèle deepseek+gemini OK.
- **`flat <qfile>`** — les nodes sont seedés pour s'adresser DIRECTEMENT entre eux (peer-to-peer, pas de contrôleur) ; le script ne fait que seeder + récolter les positions finales. Émergent. Risque boucle infinie (les modèles eux-mêmes le citent comme le pire failure mode du flat) — borné par `MAX_HOPS=5` + consigne "position finale".

Commandes : `up [name=provider/model …]` / `list` / `down` / `ask <target> <pf>` (primitive) / `orchestrated` / `flat` / `transcript [node]`. La distinction cartographie exactement le fork dry-run `cross-exam` (médié) vs `mesh` (peer-addressable) — mêmes garde-fous : ne jamais transformer un round live en vote ; `flat` maximise l'émergence mais réintroduit l'anchoring/loop mesurés.

**Lisibilité (le contenu des nodes n'est PAS lisible dans le pane tmux — redraw TUI).** Chaque node tourne avec `--session-dir ~/.pi/coms-net/sessions/<name>/` ; `qcn-transcript.py <session.jsonl>` extrait un transcript propre (assistant + toolResults + messages coms_net reçus). `quorum-coms-net.sh transcript [node]` le fait par node ; `orchestrated`/`flat` auto-dumpent `<out>/<node>.transcript.txt`. C'est la SEULE façon de lire le raisonnement complet (ex. deepseek-v4-pro), pas le pane.

# Anti-patterns à éviter

- **Pas de rôles pré-attribués** ("Codex = perf, Gemini = systémique"). Les modèles drift, les cutoffs varient, les rôles émergent rétrospectivement de la sortie.
- **Pas d'auto-critique imposée** ("liste tes angles morts"). Non-fiable : un modèle qui rate un gap rate aussi sa propre prédiction du raté. Préférer la **cross-attribution** (les autres décrivent celui-ci).
- **Pas de vote.** Cartographier les contradictions, jamais les moyenner.
- **Pas de comptage de têtes.** « 3/3 » n'est pas trois preuves : à φ̄ ≈ 0,4, c'est ≈ 1,7 avis. Au-delà de quelques contributeurs, ajouter un modèle rapporte presque rien (plafond 1/φ̄ ≈ 2,5) ; ajouter un test, un calcul vérifiable, une lecture de code ou un humain rapporte plus.
- **Synthétiseur ≠ contributeur ce run-là.** Si Claude synthétise, il ne contribue pas dans la même passe. Évite le self-favoring.

# Calibration empirique (à construire dans le temps)

Logger les sessions notables : quel contributeur a soulevé quoi, quels gaps se sont avérés importants après coup. Construit une calibration des forces observées, plus fiable que les auto-descriptions des modèles.

**φ̄ par défaut à remplacer par une mesure.** Le 0,4 de la couche 1 vient de la littérature (Mangal, *Your Six AI Models Are Really Two*, TDS 2026-10-23 ; Kim et al., *Correlated Errors in Large Language Models*, ICML 2025 ; Kohli, *Nine Judges, Two Effective Votes*, arXiv 2605.29800). Pour le mesurer sur notre lineup : 150–300 questions à réponse connue, proches de nos sujets ; matrice d'erreurs (1 = faux) par contributeur ; `φ̄` = moyenne des corrélations hors diagonale ; `n_eff` = k/(1+(k−1)φ̄), ou k/λ_max de la matrice de corrélation. La même matrice dira quels contributeurs ajoutent de l'information indépendante, ce qui permettrait de choisir la lineup par φ plutôt que par éditeur.

# Propositions futures

- `proposals/quorum-2-retain-from-fugu-fusion-2026-06-23.md` — idées à critiquer plus tard pour rendre Quorum plus générique/performant en retenant des éléments de Sakana Fugu, OpenRouter Fusion et systèmes adjacents (judge structuré, planner adaptatif, profils, registry modèles, early stopping, calibration ledger).

# Notes d'implémentation

- Le script lance les modèles sélectionnés en parallèle ; une défaillance ne bloque pas les autres.
- Tous les contributeurs ont leur harnais activé en **lecture seule** (`tool_policy: repo_tools` : `pi --tools read,grep,find,ls,git --extension {quorum_root}/git-readonly.ts`, `codex exec` en `-s danger-full-access` sous `bwrap` (son propre sandbox ne s'imbrique pas ; `-s read-only` seulement hors `bwrap`), `claude --safe-mode --tools Read,Grep,Glob,Bash --allowedTools ...`) encapsulé dans `bwrap` (lecture seule, secrets et homes masqués, credential du seul CLI concerné, environnement en liste blanche), afin de pouvoir vérifier directement le code et l'historique Git du projet sans effet de bord ni contamination.
- Multi-sampling intra-modèle (lancer chaque modèle plusieurs fois) **n'est pas** dans la v1. À ajouter si la variance intra-modèle s'avère utile à distinguer de la variance inter-modèles.
- Lentilles successives en rounds différents : voir « Round 2 — débat » ci-dessus. `quorum-round.sh` livré 2026-05-21, topologies `cross-exam` + `mesh`, validé en dry-run.

# Références conceptuelles et analogies

- [analogies_institutionnelles.md](references/analogies_institutionnelles.md) — Correspondance entre les règles de Quorum et les dispositifs qui les pratiquent déjà (méthode Delphi, théorème du jury de Condorcet, procédure contradictoire, opinions dissidentes, rôle du rapporteur).
