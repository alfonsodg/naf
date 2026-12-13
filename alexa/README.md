# Alexa skill "NAF News Radar"

Personal custom skill that plays the newest NAF report on an Echo and asks NAF
for a new one (#69). It stays in the development stage of the owner's Amazon
developer account, so it works on the Echo devices registered to that account
without publication or certification.

## What it understands

| Say | Effect |
| --- | --- |
| "Alexa, open news radar" | Welcome with the two options |
| "… play the latest report" | Plays the newest ready report; if it has no audio yet, starts it. `LatestReportIntent`; also "read the latest report", "what is new", "play the news" |
| "… prepare a new report" | Starts a "since the last one" report and its audio in the background. `NewReportIntent`; also "make a new report", "update the report" |
| "Alexa, pause / resume" | Pause and resume where it stopped |
| "Alexa, next / previous" | Next or previous story of the report |
| "Alexa, start over" | Start the report over |

Loop, shuffle, and repeat answer that they are not available.

## Files

- `skill-package/skill.json`: manifest; endpoint `https://naf.apulab.info/alexa`,
  certificate type `Trusted` (Let's Encrypt), interface `AUDIO_PLAYER`.
- `skill-package/interactionModels/custom/en-US.json`: the single `en-US`
  interaction model (invocation name `news radar`, intents
  `LatestReportIntent` and `NewReportIntent`, English sample phrases). The
  Echo devices must use English (US) for the skill to answer.

## Create the skill (owner's account)

The agent cannot sign in to Amazon, so these steps are done once by the owner.

1. Sign in to the [Alexa developer console](https://developer.amazon.com/alexa/console/ask)
   with the same Amazon account the Echo devices use.
2. Create skill: name "NAF News Radar", model **Custom**, hosting
   **Provision your own**, primary locale English (US), template **Start from scratch**.
3. Build > Interaction Model > JSON Editor: paste `skill-package/interactionModels/custom/en-US.json` and **Build skill**.
   Set the Echo language to English (US) in the Alexa app.
4. Build > Interfaces: enable **Audio Player**, Save, and build again.
5. Build > Endpoint: **HTTPS**, Default Region
   `https://naf.apulab.info/alexa`, certificate option *My development
   endpoint has a certificate from a trusted certificate authority*. Save.
6. Copy the **Skill ID** (`amzn1.ask.skill.…`) from the endpoint page and send
   it to the operator, who sets `NAF_ALEXA_SKILL_ID` on the server.
7. Test tab: set testing to **Development**. Type "open news radar" in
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
