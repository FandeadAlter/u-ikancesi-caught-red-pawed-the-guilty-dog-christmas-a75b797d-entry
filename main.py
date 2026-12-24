#!/usr/bin/env python3
"""Caught Red-Pawed: a guilty dog beside the ruined Christmas dinner.

Pure standard library. A small scanline vector renderer (ellipses,
polygons, capsules, splines) draws the scene at 2x and box-downsamples
for anti-aliasing, then a hand-written PNG encoder (zlib + struct)
writes /output/entry.png (1024x1024). Fully deterministic.
"""
import math
import os
import struct
import sys
import zlib

W = H = 1024
SS = 2  # supersampling factor


def mix(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


class Canvas:
    def __init__(self):
        self.w = W * SS
        self.h = H * SS
        self.px = bytearray(self.w * self.h * 3)

    # -- low level ------------------------------------------------------
    def _row(self, y, x0, x1, color, alpha=255):
        """Fill device pixels [x0, x1) on device row y."""
        if y < 0 or y >= self.h:
            return
        x0 = max(0, x0)
        x1 = min(self.w, x1)
        if x1 <= x0:
            return
        base = (y * self.w + x0) * 3
        n = x1 - x0
        if alpha >= 255:
            self.px[base:base + n * 3] = bytes(color) * n
        else:
            inv = 255 - alpha
            r, g, b = color
            px = self.px
            for i in range(base, base + n * 3, 3):
                px[i] = (r * alpha + px[i] * inv) // 255
                px[i + 1] = (g * alpha + px[i + 1] * inv) // 255
                px[i + 2] = (b * alpha + px[i + 2] * inv) // 255

    # -- shapes (logical 1024-space coordinates) ------------------------
    def rect(self, x0, y0, x1, y1, color, alpha=255):
        for y in range(round(y0 * SS), round(y1 * SS)):
            self._row(y, round(x0 * SS), round(x1 * SS), color, alpha)

    def vgrad(self, x0, y0, x1, y1, top, bottom):
        rows = max(1, round((y1 - y0) * SS))
        for i in range(rows):
            y = round(y0 * SS) + i
            self._row(y, round(x0 * SS), round(x1 * SS),
                      mix(top, bottom, i / rows))

    def ellipse(self, cx, cy, rx, ry, color, alpha=255):
        y0 = round((cy - ry) * SS)
        y1 = round((cy + ry) * SS)
        for y in range(y0, y1):
            t = ((y + 0.5) / SS - cy) / ry
            if abs(t) >= 1:
                continue
            dx = rx * math.sqrt(1 - t * t)
            self._row(y, round((cx - dx) * SS), round((cx + dx) * SS),
                      color, alpha)

    def circle(self, cx, cy, r, color, alpha=255):
        self.ellipse(cx, cy, r, r, color, alpha)

    def polygon(self, pts, color, alpha=255):
        ys = [p[1] for p in pts]
        y0 = round(min(ys) * SS)
        y1 = round(max(ys) * SS)
        n = len(pts)
        for y in range(y0, y1):
            fy = (y + 0.5) / SS
            xs = []
            for i in range(n):
                ax, ay = pts[i]
                bx, by = pts[(i + 1) % n]
                if (ay <= fy < by) or (by <= fy < ay):
                    xs.append(ax + (bx - ax) * (fy - ay) / (by - ay))
            xs.sort()
            for i in range(0, len(xs) - 1, 2):
                self._row(y, round(xs[i] * SS), round(xs[i + 1] * SS),
                          color, alpha)

    def rellipse(self, cx, cy, rx, ry, rot_deg, color, alpha=255):
        """Rotated ellipse as a 56-gon."""
        rot = math.radians(rot_deg)
        ca, sa = math.cos(rot), math.sin(rot)
        pts = []
        for i in range(56):
            t = 2 * math.pi * i / 56
            ex, ey = rx * math.cos(t), ry * math.sin(t)
            pts.append((cx + ex * ca - ey * sa, cy + ex * sa + ey * ca))
        self.polygon(pts, color, alpha)

    def blob(self, pts, color, alpha=255):
        """Closed Catmull-Rom spline through pts, filled."""
        out = []
        n = len(pts)
        for i in range(n):
            p0, p1, p2, p3 = (pts[(i - 1) % n], pts[i],
                              pts[(i + 1) % n], pts[(i + 2) % n])
            for j in range(10):
                t = j / 10
                t2, t3 = t * t, t * t * t
                out.append(tuple(
                    0.5 * ((2 * p1[k]) + (-p0[k] + p2[k]) * t
                           + (2 * p0[k] - 5 * p1[k] + 4 * p2[k] - p3[k]) * t2
                           + (-p0[k] + 3 * p1[k] - 3 * p2[k] + p3[k]) * t3)
                    for k in range(2)))
        self.polygon(out, color, alpha)

    def line(self, x0, y0, x1, y1, width, color, alpha=255):
        dx, dy = x1 - x0, y1 - y0
        length = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / length * width / 2, dx / length * width / 2
        self.polygon([(x0 + nx, y0 + ny), (x1 + nx, y1 + ny),
                      (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)], color, alpha)
        self.circle(x0, y0, width / 2, color, alpha)
        self.circle(x1, y1, width / 2, color, alpha)

    def polyline(self, pts, width, color, alpha=255):
        for i in range(len(pts) - 1):
            self.line(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1],
                      width, color, alpha)

    def arc(self, cx, cy, rx, ry, a0, a1, width, color, alpha=255):
        steps = max(8, int(abs(a1 - a0) / 6))
        pts = []
        for i in range(steps + 1):
            t = math.radians(a0 + (a1 - a0) * i / steps)
            pts.append((cx + rx * math.cos(t), cy + ry * math.sin(t)))
        self.polyline(pts, width, color, alpha)

    def ring(self, cx, cy, rx, ry, rot_deg, width, color, alpha=255):
        rot = math.radians(rot_deg)
        ca, sa = math.cos(rot), math.sin(rot)
        pts = []
        for i in range(65):
            t = 2 * math.pi * i / 64
            ex, ey = rx * math.cos(t), ry * math.sin(t)
            pts.append((cx + ex * ca - ey * sa, cy + ex * sa + ey * ca))
        self.polyline(pts, width, color, alpha)

    def star(self, cx, cy, r, rot_deg, color, alpha=255):
        pts = []
        for i in range(10):
            rad = r if i % 2 == 0 else r * 0.45
            t = math.radians(rot_deg - 90 + i * 36)
            pts.append((cx + rad * math.cos(t), cy + rad * math.sin(t)))
        self.polygon(pts, color, alpha)

    def rrect(self, x0, y0, x1, y1, r, color, alpha=255):
        self.rect(x0 + r, y0, x1 - r, y1, color, alpha)
        self.rect(x0, y0 + r, x1, y1 - r, color, alpha)
        for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r),
                       (x0 + r, y1 - r), (x1 - r, y1 - r)):
            self.circle(cx, cy, r, color, alpha)


def downsample(c):
    """Box-filter the supersampled canvas to W x H RGB bytes."""
    out = bytearray(W * H * 3)
    px, w = c.px, c.w
    for y in range(H):
        src = (2 * y) * w * 3
        dst = y * W * 3
        for x in range(W):
            i = src + x * 6
            j = i + w * 3
            o = dst + x * 3
            out[o] = (px[i] + px[i + 3] + px[j] + px[j + 3]) >> 2
            out[o + 1] = (px[i + 1] + px[i + 4] + px[j + 1] + px[j + 4]) >> 2
            out[o + 2] = (px[i + 2] + px[i + 5] + px[j + 2] + px[j + 5]) >> 2
    return bytes(out)


def write_png(path, rgb):
    raw = bytearray()
    stride = W * 3
    for y in range(H):
        raw.append(0)  # filter: none
        raw += rgb[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(png)
    return len(png)


# ---------------------------------------------------------------- palette
CREAM = (250, 240, 220)
RED = (178, 34, 44)
DEEP_RED = (138, 24, 34)
GOLD = (242, 192, 72)
DOG = (224, 166, 94)
DOG_DARK = (156, 96, 44)
MUZZLE = (247, 224, 184)
NOSE = (54, 40, 36)
GRAVY = (124, 73, 32)
GRAVY_LT = (154, 96, 45)
ROAST = (166, 96, 44)
GREEN = (36, 104, 62)
GREEN_DK = (27, 82, 49)
BROWN = (107, 63, 40)


def rot_pt(x, y, cx, cy, deg):
    t = math.radians(deg)
    ca, sa = math.cos(t), math.sin(t)
    return (cx + (x - cx) * ca - (y - cy) * sa,
            cy + (x - cx) * sa + (y - cy) * ca)


def pawprint(c, cx, cy, s, deg, color, alpha=220):
    """One gravy pawprint: pad plus four toes, rotated by deg."""
    pad = rot_pt(cx, cy + 6 * s, cx, cy, deg)
    c.rellipse(pad[0], pad[1], 15 * s, 12 * s, deg, color, alpha)
    for dx, dy in ((-17, -8), (-6, -15), (6, -15), (17, -8)):
        p = rot_pt(cx + dx * s, cy + dy * s, cx, cy, deg)
        c.circle(p[0], p[1], 6.5 * s, color, alpha)


def bauble(c, cx, cy, r, color):
    c.circle(cx, cy, r, color)
    c.circle(cx - r * 0.35, cy - r * 0.35, r * 0.32, (255, 255, 255), 200)
    c.rect(cx - 3, cy - r - 5, cx + 3, cy - r + 2, GOLD)


def room(c):
    c.vgrad(0, 0, W, 805, (21, 58, 49), (44, 96, 73))       # wall
    c.vgrad(0, 805, W, H, (122, 74, 46), (84, 49, 30))      # floor
    for x in range(60, W, 128):                              # floor boards
        c.line(x, 812, x - 46, H, 4, (70, 40, 24), 130)
    c.rect(0, 792, W, 810, CREAM)                            # skirting
    # warm glow behind the dog
    for r, a in ((430, 26), (350, 30), (275, 34)):
        c.circle(512, 430, r, (255, 214, 140), a)
    # garland swags + lights across the top
    lights = [(255, 90, 80), (255, 205, 80), (120, 220, 160),
              (110, 180, 255), (255, 140, 200)]
    for i, x0 in enumerate((-40, 300, 640)):
        pts = [(x0 + 38 * j, 26 + 62 * math.sin(math.pi * j / 9))
               for j in range(10)]
        c.polyline(pts, 17, GREEN_DK)
        c.polyline(pts, 9, GREEN)
        for j in range(1, 9):
            x, y = pts[j]
            c.circle(x, y + 13, 8, lights[(i + j) % len(lights)])
            c.circle(x - 2, y + 10, 2.5, (255, 255, 255), 220)


def window(c):
    c.rrect(46, 92, 302, 440, 14, CREAM)
    c.vgrad(66, 112, 282, 420, (16, 28, 66), (38, 62, 110))
    c.circle(228, 168, 34, (246, 238, 200))                  # moon
    c.circle(212, 156, 30, (22, 36, 78))
    snow = [(92, 150), (130, 205), (105, 285), (160, 140), (185, 250),
            (245, 300), (120, 365), (205, 375), (262, 215), (150, 320),
            (88, 395), (255, 130)]
    for x, y in snow:
        c.circle(x, y, 4, (240, 246, 255), 230)
    c.rect(168, 112, 180, 420, CREAM)                        # muntins
    c.rect(66, 258, 282, 270, CREAM)
    for side in (0, 1):                                      # curtains
        x = 52 if side == 0 else 296
        s = 1 if side == 0 else -1
        c.blob([(x, 96), (x + 62 * s, 110), (x + 40 * s, 250),
                (x + 58 * s, 392), (x + 16 * s, 438), (x, 430)], RED)
        c.blob([(x + 8 * s, 120), (x + 34 * s, 140), (x + 24 * s, 300),
                (x + 34 * s, 400), (x + 10 * s, 420)], DEEP_RED)
    c.rect(36, 434, 312, 454, CREAM)                         # sill
    c.ellipse(174, 452, 130, 10, (0, 0, 0), 60)


def crooked_picture(c):
    """A framed turkey portrait, knocked crooked on the wall."""
    cx, cy, deg = 772, 158, 13
    def P(x, y):
        return rot_pt(cx + x, cy + y, cx, cy, deg)
    c.polygon([P(-78, -62), P(78, -62), P(78, 62), P(-78, 62)], (120, 78, 40))
    c.polygon([P(-64, -48), P(64, -48), P(64, 48), P(-64, 48)], (238, 226, 196))
    body = [P(x, y) for x, y in ((-34, 18), (-20, -16), (18, -22),
                                 (36, 6), (24, 28), (-18, 30))]
    c.blob(body, ROAST)
    head = P(38, -26)
    c.circle(head[0], head[1], 13, ROAST)
    beak = [P(48, -30), P(62, -24), P(48, -18)]
    c.polygon(beak, GOLD)
    for dx in (-14, 12):
        a, b = P(dx, 30), P(dx, 44)
        c.line(a[0], a[1], b[0], b[1], 4, GOLD)


def tree(c):
    """Christmas tree leaning hard to the right, raided."""
    bx, by, lean = 790, 795, 15
    def P(x, y):
        return rot_pt(bx + x, by + y, bx, by, lean)
    trunk = [P(-20, 0), P(20, 0), P(14, -70), P(-14, -70)]
    c.polygon(trunk, BROWN)
    layers = [(-168, -40, 168, -40, 0, -300, GREEN_DK),
              (-138, -235, 138, -235, 0, -455, GREEN),
              (-102, -405, 102, -405, 0, -585, GREEN_DK)]
    for x0, y0, x1, y1, tx, ty, col in layers:
        c.polygon([P(x0, y0), P(x1, y1), P(tx, ty)], col)
        # scalloped branch tips along the base edge
        for j in range(7):
            t = j / 6
            p = P(x0 + (x1 - x0) * t, y0 + 6)
            c.circle(p[0], p[1], 24, col)
    # garland arcs
    for y, half in ((-150, 118), (-320, 92), (-480, 62)):
        pts = [P(-half + 2 * half * j / 12,
                 y + 34 * math.sin(math.pi * j / 12)) for j in range(13)]
        c.polyline(pts, 7, GOLD)
    ornaments = [(-95, -120, RED), (30, -95, GOLD), (105, -165, (90, 160, 230)),
                 (-55, -275, GOLD), (70, -300, RED), (-20, -375, (240, 130, 190)),
                 (48, -435, GOLD), (-38, -475, RED), (8, -530, (90, 160, 230))]
    for x, y, col in ornaments:
        p = P(x, y)
        bauble(c, p[0], p[1], 14, col)
    top = P(0, -598)
    c.star(top[0], top[1], 44, 24, GOLD)                     # star, askew
    c.star(top[0], top[1], 26, 24, (255, 224, 130))
    # one bauble mid-fall, with motion lines
    for i in range(3):
        c.line(936 + i * 22, 478, 928 + i * 22, 518, 5, (255, 255, 255), 150)
    bauble(c, 958, 556, 17, RED)



def hidden_leg(c):
    """The turkey leg 'hidden' behind the dog's back, in plain sight."""
    c.line(786, 548, 852, 484, 28, (250, 244, 228))          # bone
    c.circle(861, 476, 18, (250, 244, 228))                  # knobs
    c.circle(844, 463, 16, (250, 244, 228))
    c.rellipse(748, 594, 88, 57, -38, ROAST)                 # meat
    c.rellipse(728, 572, 56, 32, -38, (192, 122, 62))
    c.rellipse(714, 554, 28, 14, -38, (222, 158, 92), 220)   # glaze shine
    for x, y in ((774, 616), (744, 636), (708, 626)):        # bite scallops
        c.circle(x, y, 13, GRAVY)


def dog(c):
    # wagging tail peeking out on the left, motion arcs
    c.polyline([(352, 698), (278, 668), (232, 606), (216, 540)], 40, DOG, 110)
    c.polyline([(352, 698), (272, 652), (228, 584)], 44, DOG)
    c.line(228, 584, 206, 520, 34, DOG)
    c.circle(206, 520, 18, MUZZLE)
    c.arc(210, 556, 52, 68, 155, 232, 6, (255, 255, 255), 140)
    hidden_leg(c)
    # body
    c.ellipse(512, 655, 208, 218, DOG)
    c.ellipse(512, 690, 150, 165, mix(DOG, MUZZLE, 0.45))
    # paw gripping the hidden leg, at the body's right edge
    c.ellipse(730, 652, 46, 35, DOG)
    for dx in (-21, 0, 21):
        c.line(730 + dx, 630, 730 + dx, 656, 5, DOG_DARK)
    # ears: left flopped down, right flung out
    c.blob([(388, 240), (292, 288), (272, 452), (322, 566),
            (400, 540), (410, 368)], DOG_DARK)
    c.blob([(636, 240), (732, 284), (754, 436), (704, 548),
            (626, 526), (616, 366)], DOG_DARK)
    # head
    c.ellipse(512, 378, 192, 172, DOG)
    c.circle(352, 452, 62, DOG)                              # cheek fluff
    c.circle(672, 452, 62, DOG)
    c.ellipse(512, 300, 150, 96, mix(DOG, MUZZLE, 0.28))     # forehead light
    # tinsel stolen from the tree, draped over the left ear
    pts = [(316 + 7 * j, 316 + 27 * j + 13 * math.sin(j * 1.7))
           for j in range(8)]
    c.polyline(pts, 8, GOLD)
    bauble(c, 372, 528, 16, (90, 160, 230))
    # muzzle + nose
    c.ellipse(512, 468, 114, 80, MUZZLE)
    c.ellipse(512, 440, 41, 28, NOSE)
    c.ellipse(497, 430, 13, 8, (255, 255, 255), 210)
    c.circle(514, 406, 12, (84, 168, 74))                     # pea on the nose
    c.circle(510, 402, 4, (190, 235, 170))
    # gravy all over the muzzle, dripping
    c.blob([(420, 462), (448, 440), (472, 464), (458, 498),
            (426, 500), (410, 482)], GRAVY, 235)
    c.polyline([(436, 498), (434, 528)], 12, GRAVY, 235)
    c.circle(434, 536, 8, GRAVY, 235)
    c.blob([(566, 486), (596, 478), (604, 504), (578, 520),
            (558, 506)], GRAVY_LT, 220)
    # cranberry smear on the right cheek
    c.blob([(618, 420), (652, 428), (656, 458), (626, 466),
            (608, 444)], (196, 40, 58), 200)
    # mouth: tiny sheepish smile, tongue poking out sideways
    c.arc(512, 492, 34, 22, 25, 155, 7, NOSE)
    c.blob([(540, 502), (574, 506), (578, 538), (552, 548),
            (538, 526)], (240, 130, 150))
    c.line(558, 512, 560, 540, 4, (206, 96, 118))
    # eyes: huge, wide, straight at the viewer
    for ex in (436, 588):
        c.ellipse(ex, 362, 46, 56, (255, 255, 255))
        c.circle(ex, 372, 22, (46, 32, 26))
        c.circle(ex - 8, 362, 8, (255, 255, 255))
        c.circle(ex + 9, 384, 4, (255, 255, 255), 220)
        c.arc(ex, 356, 47, 57, 195, 345, 7, DOG_DARK)        # upper lid line
    # brows raised high in the middle: peak fake innocence
    c.polyline([(392, 292), (436, 272), (478, 284)], 11, DOG_DARK)
    c.polyline([(546, 284), (588, 272), (632, 292)], 11, DOG_DARK)
    c.arc(512, 262, 52, 20, 200, 340, 5, DOG_DARK, 160)      # forehead worry
    # sweat drop of pure guilt
    c.blob([(716, 268), (734, 300), (728, 330), (704, 330),
            (700, 300)], (150, 205, 245), 235)
    c.circle(712, 312, 5, (255, 255, 255), 220)
    # crooked halo, floating at a guilty angle
    c.ring(512, 160, 122, 32, -13, 38, GOLD, 60)
    c.ring(512, 160, 122, 32, -13, 17, GOLD)
    c.ring(512, 156, 122, 32, -13, 6, (255, 236, 160))
    # collar, mostly behind the bib
    c.ellipse(512, 546, 96, 28, RED)
    c.circle(428, 562, 14, GOLD)
    c.circle(428, 562, 7, (255, 224, 130))


def table(c):
    c.ellipse(512, 952, 470, 42, (0, 0, 0), 70)              # floor shadow
    c.polygon([(29, 765), (995, 765), (995, 928), (29, 928)], DEEP_RED)
    for x in range(90, 980, 74):                             # cloth folds
        c.line(x, 782, x - 8, 920, 7, (110, 18, 28), 140)
    c.rect(29, 896, 995, 906, GOLD)                          # gold hem
    c.polygon([(70, 665), (954, 665), (995, 765), (29, 765)], CREAM)
    c.polygon([(70, 665), (954, 665), (968, 700), (56, 700)],
              mix(CREAM, (214, 196, 168), 0.55))
    for x in range(52, 985, 46):                             # scalloped trim
        c.circle(x, 768, 23, CREAM)
    c.line(70, 665, 954, 665, 5, (214, 196, 168))


def bib_and_paws(c):
    # arms reaching onto the table
    c.line(384, 600, 336, 698, 74, DOG)
    c.line(640, 600, 688, 698, 74, DOG)
    # napkin bib tucked in, draped over the table front
    c.polygon([(440, 552), (584, 552), (634, 812), (390, 812)], RED)
    c.polygon([(452, 564), (572, 564), (618, 798), (406, 798)], (252, 248, 238))
    for x in range(416, 622, 40):                            # scalloped hem
        c.circle(x, 800, 20, (252, 248, 238))
    for gx in range(452, 600, 37):                           # gingham dots
        for gy in range(592, 790, 37):
            half = 60 + (gy - 564) * 46 / 234
            if abs(gx - 512) < half - 14:
                c.circle(gx, gy, 7, RED, 70)
    # the evidence, worn proudly: gravy stains + a cranberry pawprint
    c.blob([(444, 644), (478, 616), (522, 622), (542, 652),
            (516, 682), (472, 690), (446, 668)], GRAVY, 225)
    for x, y, r in ((436, 622, 8), (552, 640, 7), (530, 694, 6)):
        c.circle(x, y, r, GRAVY, 225)
    c.polyline([(470, 686), (468, 714)], 10, GRAVY, 225)
    c.circle(468, 722, 7, GRAVY, 225)
    pawprint(c, 566, 730, 1.15, 18, (196, 40, 58), 215)
    c.circle(452, 748, 10, (84, 168, 74))                     # stray pea
    # front paws planted on the table, one gravy-coated
    for px, coated in ((330, True), (694, False)):
        c.ellipse(px, 712, 64, 42, DOG)
        if coated:
            c.blob([(px - 58, 700), (px - 20, 676), (px + 26, 684),
                    (px + 34, 718), (px - 8, 742), (px - 52, 730)],
                   GRAVY, 230)
        for dx in (-32, 0, 32):
            c.line(px + dx, 690, px + dx, 722, 5, DOG_DARK)


def ruined_dinner(c):
    # --- the turkey: mostly a memory on its platter (left)
    c.ellipse(222, 734, 152, 34, (196, 202, 212))
    c.ellipse(222, 728, 132, 27, (226, 231, 238))
    c.ellipse(222, 730, 120, 22, GRAVY, 200)                 # gravy lake
    c.rellipse(222, 688, 102, 54, -7, ROAST)                 # carcass
    c.rellipse(206, 668, 66, 32, -7, (192, 122, 62))
    c.ellipse(238, 692, 52, 30, (96, 52, 26))                 # hollow middle
    for i in range(4):                                       # rib bones
        x = 192 + i * 28
        c.polyline([(x, 716), (x - 6, 686), (x + 2, 664)], 8, (250, 244, 228))
    c.line(150, 660, 112, 606, 20, (250, 244, 228))          # last drumstick bone
    c.circle(106, 598, 14, (250, 244, 228))
    c.circle(122, 590, 12, (250, 244, 228))
    c.rellipse(158, 652, 30, 20, -35, ROAST)                 # scrap of meat
    # --- tipped gravy boat, still pouring toward the pawprints
    c.rellipse(272, 760, 42, 23, 24, (226, 231, 238))
    c.ellipse(248, 748, 19, 11, GRAVY)
    c.polyline([(244, 756), (222, 772), (200, 780)], 13, GRAVY, 235)
    c.ellipse(190, 785, 30, 10, GRAVY, 235)
    # --- overturned candle, wax everywhere, smoke curl (right)
    c.ellipse(822, 750, 86, 17, (252, 244, 224), 235)        # wax puddle
    c.ellipse(822, 748, 58, 15, GOLD)                        # holder
    c.rellipse(818, 720, 74, 22, 17, RED)                    # fallen candle
    for t in (-0.55, -0.18, 0.18, 0.55):
        x = 818 + 74 * t * 0.956
        y = 720 + 74 * t * 0.292
        c.line(x - 6, y - 19, x + 6, y + 19, 9, CREAM)
    c.line(886, 744, 900, 754, 5, NOSE)                      # wick
    c.polyline([(890, 736), (876, 702), (892, 670), (880, 638)],
               7, (205, 212, 220), 225)                      # smoke
    # --- tipped wine glass + spill
    c.ellipse(930, 752, 52, 13, (150, 24, 44), 225)
    c.polygon([(892, 688), (934, 676), (940, 716), (904, 730)],
              (205, 228, 240), 190)
    c.line(918, 724, 946, 748, 6, (205, 228, 240))
    c.ellipse(946, 752, 20, 7, (205, 228, 240), 190)
    # --- broken plate shards
    for pts in ([(716, 752), (758, 738), (764, 758), (728, 764)],
                [(770, 756), (800, 748), (806, 764), (778, 768)],
                [(700, 736), (724, 730), (726, 744), (706, 748)]):
        c.polygon(pts, (240, 242, 246))
    # --- Santa hat abandoned on the table (far left)
    c.blob([(86, 706), (96, 652), (140, 628), (168, 656),
            (150, 700)], RED)
    c.rellipse(126, 704, 52, 16, -6, (252, 248, 238))
    c.circle(168, 652, 17, (252, 248, 238))
    # --- bent fork, scattered peas and cranberries everywhere
    c.polyline([(96, 762), (150, 748), (196, 756)], 6, (196, 202, 212))
    peas = [(120, 728), (318, 700), (352, 742), (640, 748), (700, 716),
            (782, 706), (860, 700), (470, 742), (560, 752), (250, 756),
            (920, 716), (612, 706)]
    for x, y in peas:
        c.circle(x, y, 9, (84, 168, 74))
        c.circle(x - 3, y - 3, 3, (170, 225, 150))
    for x, y in ((300, 726), (668, 736), (840, 732), (180, 744), (520, 756)):
        c.circle(x, y, 10, (196, 40, 58))
        c.circle(x - 3, y - 3, 3, (255, 170, 180))
    # gravy splatters across the cloth
    for x, y, r in ((392, 706, 12), (612, 726, 10), (286, 752, 9),
                    (756, 724, 8), (128, 716, 8)):
        c.circle(x, y, r, GRAVY, 200)


def trail_and_floor(c):
    # gravy pawprints: across the table front, straight to the culprit
    prints = [(132, 862, -24), (196, 832, 14), (262, 856, -18),
              (322, 820, 16), (382, 842, -12)]
    for x, y, deg in prints:
        pawprint(c, x, y, 1.25, deg, GRAVY, 215)
    pawprint(c, 660, 852, 1.25, 20, (196, 40, 58), 200)      # cranberry set
    pawprint(c, 736, 824, 1.25, -14, (196, 40, 58), 200)
    # ...and across the floor from the door
    for x, y, deg in ((150, 982, -30), (238, 962, 12), (330, 984, -16),
                      (424, 960, 18)):
        pawprint(c, x, y, 1.35, deg, GRAVY, 205)
    # overturned, licked-clean dog bowl (bottom left)
    pts = [(136 + 54 * math.cos(math.radians(180 - 9 * i)),
            986 - 44 * math.sin(math.radians(180 - 9 * i)))
           for i in range(21)]
    c.polygon(pts, RED)
    c.ellipse(136, 986, 58, 12, DEEP_RED)
    c.line(196, 990, 238, 976, 15, (250, 244, 228))          # gnawed bone
    c.circle(244, 972, 11, (250, 244, 228))
    c.circle(232, 962, 10, (250, 244, 228))
    # squashed present (bottom right)
    c.polygon([(872, 928), (972, 928), (984, 992), (862, 992)], (52, 110, 170))
    c.polygon([(862, 928), (982, 928), (972, 906), (880, 900)], (70, 134, 198))
    c.line(924, 904, 928, 992, 13, GOLD)
    c.line(866, 958, 980, 958, 13, GOLD)
    bauble(c, 826, 972, 18, GOLD)                            # escaped bauble


def scene(c):
    room(c)
    window(c)
    crooked_picture(c)
    tree(c)
    dog(c)
    table(c)
    ruined_dinner(c)
    bib_and_paws(c)
    trail_and_floor(c)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else (
        "/output/entry.png" if os.path.isdir("/output") else "entry.png")
    canvas = Canvas()
    scene(canvas)
    size = write_png(out, downsample(canvas))
    print(f"wrote {out}: {W}x{H}, {size} bytes")


if __name__ == "__main__":
    main()
