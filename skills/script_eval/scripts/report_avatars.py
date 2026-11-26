"""Small original vector portraits for each panel seat."""

from reportlab.lib.colors import HexColor
from reportlab.platypus import Flowable


# Background, complexion, shadow, hair, clothing, neckline.
PALETTES = {
    "编剧": ("#EDE8FA", "#F6BC9C", "#EFA382", "#392D55", "#8580D1", "#D7CFFC"),
    "导演": ("#E6F0FD", "#F2AD85", "#D48460", "#2B3858", "#4E6DA9", "#C3D8FC"),
    "制片": ("#E4F2EC", "#CF916E", "#B66F50", "#283D36", "#4D9179", "#CAEBDF"),
    "宣传": ("#FDEBE8", "#FAC6A5", "#F5A58D", "#7D4650", "#E37E75", "#FFE0D2"),
    "市场": ("#F2ECF9", "#E7A97F", "#D68767", "#252E49", "#6B6AAF", "#CBD2F4"),
    "目标观众视角": ("#FCF1DE", "#F7BB9B", "#DD906F", "#5D3D44", "#E1A653", "#FFF0C9"),
}


def fill_shape(canvas, color, start, *segments):
    path = canvas.beginPath()
    path.moveTo(*start)
    for points in segments:
        if len(points) == 2:
            path.lineTo(*points)
        else:
            path.curveTo(*points)
    path.close()
    canvas.setFillColor(HexColor(color))
    canvas.drawPath(path, stroke=0, fill=1)


def dot(canvas, x, y, radius, color):
    canvas.setFillColor(HexColor(color))
    canvas.circle(x, y, radius, stroke=0, fill=1)


def stroke_curve(canvas, color, width, start, *segments):
    path = canvas.beginPath()
    path.moveTo(*start)
    for points in segments:
        path.curveTo(*points)
    canvas.setStrokeColor(HexColor(color))
    canvas.setLineWidth(width)
    canvas.setLineCap(1)
    canvas.drawPath(path, stroke=1, fill=0)


class JudgeAvatar(Flowable):
    def __init__(self, role, size=35):
        super().__init__()
        self.role = role
        self.width = size
        self.height = size

    def draw(self):
        c = self.canv
        role = self.role
        bg, skin, shadow, hair, shirt, collar = PALETTES[role]
        c.saveState()
        c.scale(self.width / 100, self.height / 100)
        frame = c.beginPath()
        frame.circle(50, 50, 49)
        c.clipPath(frame, stroke=0, fill=0)
        dot(c, 50, 50, 50, bg)

        if role in ("编剧", "宣传"):
            fill_shape(c, hair, (25, 32), (18, 51, 19, 72, 29, 81),
                       (40, 91, 60, 92, 74, 75), (82, 64, 77, 44, 84, 32), (68, 27), (25, 32))
        if role == "目标观众视角":
            dot(c, 72, 47, 16, hair)
            dot(c, 77, 37, 9, hair)

        fill_shape(c, shirt, (1, 0), (5, 21, 23, 33, 41, 35), (59, 35),
                   (77, 33, 95, 21, 99, 0))
        fill_shape(c, skin, (41, 33), (43, 38, 43, 43, 43, 49), (57, 49),
                   (57, 43, 57, 38, 60, 33), (54, 29, 46, 29, 41, 33))
        fill_shape(c, shadow, (43, 42), (53, 39, 56, 44, 58, 47), (44, 48))
        stroke_curve(c, collar, 2.3, (40, 32), (47, 27, 54, 27, 61, 32))

        dot(c, 28.5, 55, 6.6, skin)
        dot(c, 71.5, 55, 6.6, skin)
        fill_shape(c, skin, (29, 57), (27, 78, 37, 84, 51, 83), (67, 83, 74, 74, 72, 57),
                   (71, 45, 64, 38.5, 51, 38.5), (38, 38.5, 29, 46, 29, 57))

        if role == "导演":
            fill_shape(c, hair, (27, 62), (20, 76, 31, 88, 48, 89),
                       (64, 90, 73, 83, 74, 71), (84, 69, 89, 63, 78, 61),
                       (63, 63, 52, 66, 41, 65), (27, 62))
            stroke_curve(c, "#B8CDF4", 1.8, (33, 74), (42, 77, 52, 78, 63, 75))
        elif role == "制片":
            for x, y, radius in ((32, 72, 11), (42, 79, 10), (54, 81, 10), (66, 76, 10), (71, 68, 7)):
                dot(c, x, y, radius, hair)
        elif role == "市场":
            fill_shape(c, hair, (25, 61), (23, 80, 35, 89, 51, 86),
                       (61, 89, 76, 81, 76, 64), (71, 59), (68, 72),
                       (61, 73, 54, 81, 50, 81), (43, 70, 31, 70, 28, 59))
        else:
            fill_shape(c, hair, (25, 54), (22, 76, 31, 89, 50, 88),
                       (71, 88, 79, 74, 73, 60), (63, 62, 51, 72, 46, 79),
                       (41, 66, 36, 63, 30, 63), (25, 54))

        for x in (41, 60):
            dot(c, x, 58, 2.0, "#273445")
            dot(c, x - 2.0, 50.5, 2.25, shadow)
        stroke_curve(c, "#914F45", 1.8, (45, 49), (48, 44.6, 55, 44.6, 58, 49))

        if role in ("编剧", "市场"):
            c.setStrokeColor(HexColor("#516282"))
            c.setLineWidth(1.65)
            for x in (41, 60):
                c.roundRect(x - 7, 52.3, 14, 11, 4, stroke=1, fill=0)
            c.line(48, 58.6, 53, 58.6)
        if role == "宣传":
            stroke_curve(c, "#FFD57E", 3, (60, 73), (64, 72, 67, 71, 69, 68))
            dot(c, 72, 50, 2.85, "#FFD57E")
        if role == "目标观众视角":
            dot(c, 72, 73, 3.4, "#FFE4A2")

        c.restoreState()
