"""Cairo artwork shared by the overlay and preferences."""
import math
import cairo
import gi
gi.require_version("Pango", "1.0")
gi.require_foreign("cairo")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Pango, PangoCairo
from math import sin, cos, pi

WIDTH, HEIGHT = 448, 178
SCALE = .70
CENTER_Y = 32


def rgba(hexcolor, alpha=1):
    return (*[int(hexcolor[i:i+2], 16)/255 for i in (0, 2, 4)], alpha)


def capsule(ctx, x, y, w, h, r):
    ctx.new_sub_path()
    for i, (a, b) in enumerate([(x+w-r, y+r), (x+w-r, y+h-r), (x+r, y+h-r), (x+r, y+r)]):
        ctx.arc(a, b, r, (i-1)*pi/2, i*pi/2)
    ctx.close_path()


def ribbon(ctx, t, width, height, level, phase):
    """Layer offset, twisting filaments with a common envelope and fading edges."""
    ctx.save()
    ctx.set_operator(cairo.OPERATOR_ADD)
    for pos, color in [(-.49, "00dfed"), (.03, "5445ff"), (.54, "fa379a")]:
        x = width * (pos + .06*sin(t*1.7)) / 2
        ctx.save()
        ctx.translate(x, 0)
        ctx.scale(width*.31, height*.91)
        glow = cairo.RadialGradient(0, 0, 0, 0, 0, 1)
        glow.add_color_stop_rgba(0, *rgba(color, .17+level*.11))
        glow.add_color_stop_rgba(1, *rgba(color, 0))
        ctx.set_source(glow)
        ctx.paint()
        ctx.restore()

    for group, colors in enumerate([("00f8cb", "25bbfa", "7853ed", "ff5398"),
                                    ("0099ff", "7f71ff", "fd4ddf", "ff8c55"),
                                    ("07fff2", "91edff", "a48cff", "ff679e")]):
        speed = 3.3 if phase == "working" else 1.6
        p = group*2.08 + t * speed * (-1 if group == 2 else 1)
        points = []
        for j in range(97):
            x = j/48 - 1
            env = max(0, 1-x*x)**1.9
            amp = height * env * (.38+.25*level+.11*sin(t*2.4+group))
            y = amp * (.64*sin(x*6+p) + .33*sin(10*x-t*1.9+group))
            twist = env*height*.27*sin(5*x-p*.71+group)
            points.append((width*x/2, y, twist))
        for n in range(10):
            a = n/9
            grad = cairo.LinearGradient(-width/2, 0, width/2, 0)
            for h, color in enumerate(colors):
                grad.add_color_stop_rgba([0, .37, .65, 1][h], *rgba(color, .69 if n == 0 else .08))
            ctx.set_source(grad)
            ctx.set_line_width((1.3 if n == 0 else .72)*max(1,height/30))
            for x, y, twist in points:
                ctx.line_to(x, y + a*twist)
            ctx.stroke()
    ctx.restore()


def draw(ctx, phase, t, level=0, caption="", hover=False, appear=1):
    ctx.save()
    ctx.set_operator(cairo.OPERATOR_SOURCE)
    ctx.set_source_rgba(0, 0, 0, 0)
    ctx.paint()
    ctx.set_operator(cairo.OPERATOR_OVER)
    ctx.translate(WIDTH/2, CENTER_Y - 7*(1-appear))
    ctx.save()
    ctx.scale(SCALE, SCALE)
    ctx.scale(.85+.15*appear, .9+.1*appear)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    for i in range(11, 0, -1):
        capsule(ctx, -157-i, -28-i, 314+2*i, 62+2*i, 31+i)
        ctx.set_source_rgba(0, .01, .04, .028)
        ctx.fill()
    capsule(ctx, -157, -31, 314, 62, 31)
    ctx.set_source_rgba(.034, .043, .078, .98)
    ctx.fill_preserve()
    border = cairo.LinearGradient(-150, -31, 146, 31)
    for x, col in [(0,"4be7e8"),(.33,"7475cc"),(.65,"965ae2"),(1,"fb89ae")]:
        border.add_color_stop_rgba(x, *rgba(col, .52))
    ctx.set_source(border)
    ctx.set_line_width(1.1)
    ctx.stroke_preserve()
    ctx.save()
    ctx.clip()
    if phase == "speaking":
        level = .52+.31*sin(t*10)+.14*cos(t*17)
    ribbon(ctx, t, 202, 28, level, phase)
    ctx.restore()
    # Microphone, speaker, or orbiting dots.
    ctx.save()
    ctx.translate(-126, 0)
    ctx.set_source_rgba(*rgba("85f5ed" if phase != "error" else "ff8878"))
    ctx.set_line_width(1.7)
    if phase == "working":
        for k in range(3):
            ctx.arc(k*6-6, -2.4*sin(t*6-k*1.7), 1.65, 0, 2*pi)
            ctx.fill()
    elif phase == "speaking":
        ctx.move_to(-8,-3)
        for point in [(-5,-3),(0,-7),(0,7),(-5,3),(-8,3)]:
            ctx.line_to(*point)
        ctx.close_path()
        ctx.fill()
        for r in (5,9):
            ctx.arc(-1,0,r,-.75,.75)
            ctx.stroke()
    else:
        capsule(ctx, -3.1, -9, 6.2, 11.6, 3.1)
        ctx.fill()
        ctx.arc(0, -1, 6.8, 0, pi)
        ctx.move_to(0, 6)
        ctx.line_to(0, 9)
        ctx.stroke()
    ctx.restore()
    ctx.arc(126, 0, 16, 0, 2*pi)
    ctx.set_source_rgba(1, 1, 1, .21 if hover else .075)
    ctx.fill()
    ctx.set_source_rgba(1,1,1,.87)
    for d in (-1,1):
        ctx.move_to(126-4.4, d*4.4)
        ctx.line_to(126+4.4, -d*4.4)
    ctx.set_line_width(1.7)
    ctx.stroke()
    ctx.restore()
    if caption:
        layout = PangoCairo.create_layout(ctx)
        font = Pango.FontDescription("Ubuntu Medium")
        font.set_absolute_size(13*Pango.SCALE)
        layout.set_font_description(font)
        layout.set_text(caption, -1)
        if phase == "review":
            layout.set_width(397*Pango.SCALE)
            layout.set_alignment(Pango.Alignment.CENTER)
            layout.set_wrap(Pango.WrapMode.WORD_CHAR)
        elif layout.get_pixel_size()[0] > 397:
            layout.set_width(397*Pango.SCALE)
            layout.set_ellipsize(Pango.EllipsizeMode.END)
        w, h = layout.get_pixel_size()
        if phase == "review":
            w = 397
        height = max(29, h+14)
        capsule(ctx, -w/2-14, 29, w+28, height, 14.5)
        ctx.set_source_rgba(.04,.05,.09,.95)
        ctx.fill()
        ctx.move_to(-w/2, 29+(height-h)/2)
        ctx.set_source_rgb(.97,.97,1)
        PangoCairo.show_layout(ctx, layout)
    ctx.restore()


def icon():
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 256, 256)
    ctx = cairo.Context(surface)
    capsule(ctx, 8, 8, 240, 240, 64)
    base = cairo.LinearGradient(0,0,220,256)
    base.add_color_stop_rgb(0,*rgba("212b49")[:3])
    base.add_color_stop_rgb(1,*rgba("090917")[:3])
    ctx.set_source(base)
    ctx.fill_preserve()
    ctx.clip()
    ctx.translate(128,128)
    ribbon(ctx, 2.25, 221, 95, 1, "listening")
    return surface
