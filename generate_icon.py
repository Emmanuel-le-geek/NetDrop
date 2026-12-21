"""Génère les icônes assets/netdrop.ico et assets/netdrop.png pour NetDrop."""

from pathlib import Path
from PIL import Image, ImageDraw


def draw_netdrop_icon(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Fond arrondi bleu-nuit dégradé visuel
    pad = int(size * 0.06)
    radius = int(size * 0.22)
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(15, 23, 42, 255),
        outline=(56, 189, 248, 255),
        width=max(2, int(size * 0.035)),
    )

    # Lueur interne subtile
    inner_pad = int(size * 0.14)
    draw.rounded_rectangle(
        [inner_pad, inner_pad, size - inner_pad, size - inner_pad],
        radius=int(size * 0.16),
        fill=(30, 41, 59, 255),
    )

    # Deux flèches P2P opposées + deux nœuds réseau
    cyan = (56, 189, 248, 255)
    blue = (59, 130, 246, 255)
    emerald = (34, 197, 94, 255)
    white = (248, 250, 252, 255)

    w = max(3, int(size * 0.06))

    # Ligne / flèche droite (haut)
    y_top = int(size * 0.39)
    x_l = int(size * 0.28)
    x_r = int(size * 0.72)
    draw.line([(x_l, y_top), (x_r - int(size * 0.08), y_top)], fill=cyan, width=w)
    draw.polygon(
        [
            (x_r, y_top),
            (x_r - int(size * 0.14), y_top - int(size * 0.10)),
            (x_r - int(size * 0.14), y_top + int(size * 0.10)),
        ],
        fill=cyan,
    )

    # Ligne / flèche gauche (bas)
    y_bot = int(size * 0.61)
    draw.line([(x_l + int(size * 0.08), y_bot), (x_r, y_bot)], fill=blue, width=w)
    draw.polygon(
        [
            (x_l, y_bot),
            (x_l + int(size * 0.14), y_bot - int(size * 0.10)),
            (x_l + int(size * 0.14), y_bot + int(size * 0.10)),
        ],
        fill=blue,
    )

    # Points lumineux P2P aux coins opposés
    r_dot = int(size * 0.065)
    draw.ellipse([x_l - r_dot, y_top - r_dot, x_l + r_dot, y_top + r_dot], fill=emerald, outline=white, width=max(1, int(size * 0.015)))
    draw.ellipse([x_r - r_dot, y_bot - r_dot, x_r + r_dot, y_bot + r_dot], fill=emerald, outline=white, width=max(1, int(size * 0.015)))

    return img


def main() -> None:
    out_dir = Path(__file__).resolve().parent / "assets"
    out_dir.mkdir(parents=True, exist_ok=True)
    icon_256 = draw_netdrop_icon(256)
    icon_256.save(out_dir / "netdrop.png", format="PNG")
    sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    icon_256.save(out_dir / "netdrop.ico", format="ICO", sizes=sizes)
    print(f"Icônes générées dans {out_dir}")


if __name__ == "__main__":
    main()
