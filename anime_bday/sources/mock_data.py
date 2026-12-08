from __future__ import annotations

from typing import List

from anime_bday.models import CharacterInfo


def get_mock_birthday_characters(month: int, day: int) -> List[CharacterInfo]:
    """Curated mock characters for offline dry-runs and UI preview."""
    return [
        CharacterInfo(
            source="mock",
            character_id="mock-1001",
            name_full="Hoshino Ai",
            name_native="星野アイ",
            name_zh="星野爱",
            series_title="Oshi no Ko",
            series_native="【推しの子】",
            birthday_month=month,
            birthday_day=day,
            gender="Female",
            favourites=18420,
            description=(
                "A radiant idol with long violet-indigo hair, sparkling star-patterned magenta eyes, "
                "a bunny hairpin, warm energetic smile, and a deep love for making everyone happy."
            ),
            description_zh=(
                "拥有紫罗兰色长发与闪耀星瞳的人气偶像，元气温柔又充满舞台魅力，"
                "最喜欢在特别的日子里与重要的人一起品尝甜点、拍下纪念照。"
            ),
            site_url="https://anilist.co/",
            extra_tags=["Idol", "Starry Eyes", "Violet Hair"],
        ),
        CharacterInfo(
            source="mock",
            character_id="mock-1002",
            name_full="Makise Kurisu",
            name_native="牧瀬紅莉栖",
            name_zh="牧濑红莉栖",
            series_title="Steins;Gate",
            series_native="シュタインズ・ゲート",
            birthday_month=month,
            birthday_day=day,
            gender="Female",
            favourites=26950,
            description=(
                "A brilliant young neuroscience researcher with long chestnut-red hair, violet eyes, "
                "white dress shirt, red necktie, khaki jacket, and playful tsundere charm."
            ),
            description_zh=(
                "拥有栗红色长发与紫罗兰眼眸的天才少女研究者，外冷内热、嘴硬心软，"
                "在生日这天也会偷偷期待实验室伙伴的惊喜派对。"
            ),
            site_url="https://anilist.co/",
            extra_tags=["Lab Member 004", "Chestnut Hair", "Red Tie"],
        ),
    ]
