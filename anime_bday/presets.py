"""Shared style descriptions for planning, covers and individual panels."""
from dataclasses import dataclass


@dataclass(frozen=True)
class StylePreset:
    id: str
    name_zh: str
    summary_zh: str
    prompt_en: str

    def apply(self, prompt: str) -> str:
        return f"{prompt.rstrip()}\nArt direction: {self.prompt_en}"


DEFAULT_STYLE = "classic_cel"
PRESETS = {
    preset.id: preset
    for preset in (
        StylePreset(DEFAULT_STYLE, "日系官方贺图风", "明快赛璐璐、通透高光、细腻立绘",
                    "Use crisp anime cel shading, luminous highlights and precise character linework."),
        StylePreset("cinematic_glow", "剧场版电影光影", "高饱和天空与晚霞、体积光束、电影景深",
                    "Frame the character in cinematic depth with saturated skies and shafts of light."),
        StylePreset("watercolor_soft", "治愈水彩绘本风", "手绘水彩笔触、淡雅纸纹、温暖童话氛围",
                    "Layer translucent watercolor washes over warm, lightly textured storybook paper."),
        StylePreset("chibi_sticker", "Q版手账萌系风", "二头身比例、甜点与手账贴纸元素",
                    "Use two-head-tall chibi proportions with sweets and scrapbook sticker details."),
        StylePreset("fashion_magazine", "时尚杂志封面风", "潮流私服、棚拍布光、杂志人像构图",
                    "Compose an editorial anime portrait with contemporary clothing and studio lighting."),
        StylePreset("retro_90s", "90年代复古赛璐璐", "胶片颗粒、复古动画色阶与柔和光晕",
                    "Use a 1990s anime cel palette, soft halation and fine film grain."),
    )
}


def get_preset(preset_id: str = "") -> StylePreset:
    try:
        return PRESETS[preset_id or DEFAULT_STYLE]
    except KeyError:
        raise ValueError(f"Unknown style preset: {preset_id}") from None


def list_presets() -> list[dict]:
    return [{"id": p.id, "name_zh": p.name_zh, "summary_zh": p.summary_zh,
             "is_default": p.id == DEFAULT_STYLE} for p in PRESETS.values()]
