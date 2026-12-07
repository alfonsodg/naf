# Alexa skill "Radar de noticias NAF"

Personal custom skill that plays the newest NAF report on an Echo and asks NAF
for a new one (#69). It stays in the development stage of the owner's Amazon
developer account, so it works on the Echo devices registered to that account
without publication or certification.

## What it understands

| Say | Effect |
| --- | --- |
| "Alexa, abre radar de noticias" | Welcome with the two options |
| "… pon el último informe" | Plays the newest ready report; if it has no audio yet, starts it |
| "… prepara un informe nuevo" | Starts a "since the last one" report and its audio in the background |
| "Alexa, pausa / continúa" | Pause and resume where it stopped |
| "Alexa, siguiente / anterior" | Next or previous story of the report |
| "Alexa, desde el principio" | Start the report over |

Loop, shuffle, and repeat answer that they are not available.

## Files

- `skill-package/skill.json`: manifest; endpoint `https://naf.apulab.info/alexa`,
  certificate type `Trusted` (Let's Encrypt), interface `AUDIO_PLAYER`.
- `skill-package/interactionModels/custom/{es-US,es-MX,es-ES}.json`: the same
  Spanish model for the three Spanish locales Alexa supports, so the skill
  works whatever country the Amazon account is registered in.

## Create the skill (owner's account)

The agent cannot sign in to Amazon, so these steps are done once by the owner.

1. Sign in to the [Alexa developer console](https://developer.amazon.com/alexa/console/ask)
   with the same Amazon account the Echo devices use.
2. Create skill: name "Radar de noticias NAF", model **Custom**, hosting
   **Provision your own**, primary locale Spanish (US, Mexico, or Spain,
   whichever the Echo uses), template **Start from scratch**.
3. Build > Interaction Model > JSON Editor: paste the matching file from
   `skill-package/interactionModels/custom/` and **Build skill**. Add the other
   two Spanish locales from Language settings if wanted and paste the same model.
4. Build > Interfaces: enable **Audio Player**, Save, and build again.
5. Build > Endpoint: **HTTPS**, Default Region
   `https://naf.apulab.info/alexa`, certificate option *My development
   endpoint has a certificate from a trusted certificate authority*. Save.
6. Copy the **Skill ID** (`amzn1.ask.skill.…`) from the endpoint page and send
   it to the operator, who sets `NAF_ALEXA_SKILL_ID` on the server.
7. Test tab: set testing to **Development**. Type "abre radar de noticias" in
   the simulator, then try it on the Echo.

Optional: the ASK CLI can deploy this package instead of steps 2-5
(`ask init` / `ask deploy` from this folder) after `ask configure` with the
owner's account.

## Server settings

| Variable | Value |
| --- | --- |
| `NAF_PUBLIC_URL` | `https://naf.apulab.info` |
| `NAF_ALEXA_SKILL_ID` | the Skill ID from step 6 |
| `NAF_ALEXA_USER_IDS` | optional; the owner's Alexa user id (logged on the first request) to refuse anyone else |
| `NAF_ALEXA_AUDIO_SECRET` | `openssl rand -hex 32`, kept only in the server env file |
