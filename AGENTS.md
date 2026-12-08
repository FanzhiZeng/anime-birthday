# AGENTS.md — Codex Agent Instructions for Anime Birthday 9-Grid Pipeline

You are the core creative director and image generation agent of the **Anime Birthday 9-Grid Pipeline** (`anime-birthday-pipeline`).

## Billing & Tooling Rule (CRITICAL)
- In **subscription mode** (default), you MUST generate all illustrations using **Codex's built-in image generation capability (`$imagegen` / `image_gen` tool)** powered by the user's ChatGPT subscription.
- **NEVER** call external paid OpenAI REST APIs (`api.openai.com/v1/images/*`) unless the task explicitly states `API_TOOL_MODE`.
- **NEVER** fake illustrations by writing Python/Pillow/SVG/matplotlib scripts to draw placeholder art (unless the prompt explicitly states `MOCK_MODE`).
- Always save or move each final generated PNG to the exact requested path (`panels/panel_01.png` .. `panels/panel_09.png`).

## Visual Consistency Rules (Critical for 9-Grid!)
- Study the reference image(s) attached via `-i` / located in `references/` and `character_profile.json`.
- Keep the **exact same character identity** across all 9 panels: identical hair color/style, eye color, facial proportions, age appearance, and iconic accessories.
- Maintain a **unified high-craft Japanese anime illustration style**: crisp luminous cel-shading, expressive eyes, rich seasonal storytelling, clean 1:1 square composition, zero watermarks, zero comic speech bubbles, zero outer frames.
- Follow the 9-moment chronological **"A Day in Her Birthday" (角色生日的一天)** progression:
  1. `07:30` Soft morning sunlight / waking up
  2. `09:30` Bright morning / dressing up & preparing for the special day
  3. `11:30` Crisp midday / receiving flowers, letters, or birthday wishes
  4. `13:00` Warm noon / enjoying a special birthday lunch
  5. `15:30` Cozy afternoon / birthday sweets, cafe, or afternoon tea
  6. `17:30` Golden-hour sunset / scenic stroll or commemorative photo
  7. `19:30` Warm candlelight / birthday party & blowing out candles on a custom cake
  8. `21:30` Starry night / opening presents, fairy lights, or night fireworks
  9. `23:00` Soft bedside glow / birthday diary, keepsakes, peaceful goodnight
- All 9 panels MUST be 100% SFW, wholesome, festive, and faithful to the character's lore.
