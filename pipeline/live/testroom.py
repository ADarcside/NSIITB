"""
Namma Space: a small furnished room that exists only as numbers. The tests film it, and the installer uses it to warm up.

Bed, cupboard and table; what a camera sees is worked out exactly, so the result can be compared with the truth.
"""

import numpy as np

SIZE = (5.0, 3.4, 2.6)                                    # length (x), width (z), height
BOXES = {                                                 # x0, z0, x1, z1, y0, y1, colour
    "bed": (-2.5, -1.7, -0.5, -0.7, 0.0, 0.55, (150, 60, 60)),
    "cupboard": (1.9, 0.2, 2.5, 1.7, 0.0, 2.0, (110, 80, 50)),
    "table": (0.6, -1.7, 1.8, -1.1, 0.70, 0.75, (60, 90, 150)),
}


def room_points(step=0.03, seed=0):
    """Points on floor, ceiling, walls and furniture: xyz, normal, colour (0 to 1). World frame of a scene."""
    rng = np.random.default_rng(seed)
    l, w, h = SIZE
    out = []

    def face(axis, at, a, b, sign, colour):
        """Rectangle on the plane axis=at, spanning a..b on the two other axes."""
        other = [k for k in range(3) if k != axis]
        n = [max(1, int(round((b[i] - a[i]) / step))) for i in range(2)]
        u, v = np.meshgrid(*[(np.arange(n[i]) + 0.5) / n[i] * (b[i] - a[i]) + a[i] for i in range(2)], indexing="ij")
        p = np.zeros((u.size, 3))
        p[:, axis], p[:, other[0]], p[:, other[1]] = at, u.ravel(), v.ravel()
        nrm = np.zeros(3)
        nrm[axis] = sign
        out.append((p, np.tile(nrm, (len(p), 1)), np.tile(np.array(colour) / 255.0, (len(p), 1))))

    face(1, 0, (-l / 2, -w / 2), (l / 2, w / 2), 1, (120, 110, 100))
    face(1, h, (-l / 2, -w / 2), (l / 2, w / 2), -1, (235, 235, 230))
    face(0, -l / 2, (0, -w / 2), (h, w / 2), 1, (200, 195, 180))
    face(0, l / 2, (0, -w / 2), (h, w / 2), -1, (200, 195, 180))
    face(2, -w / 2, (-l / 2, 0), (l / 2, h), 1, (190, 200, 190))
    face(2, w / 2, (-l / 2, 0), (l / 2, h), -1, (190, 200, 190))
    for x0, z0, x1, z1, y0, y1, c in BOXES.values():
        face(1, y1, (x0, z0), (x1, z1), 1, c)
        if y0 > 0:
            face(1, y0, (x0, z0), (x1, z1), -1, c)
        face(0, x0, (y0, z0), (y1, z1), -1, c)
        face(0, x1, (y0, z0), (y1, z1), 1, c)
        face(2, z0, (x0, y0), (x1, y1), -1, c)
        face(2, z1, (x0, y0), (x1, y1), 1, c)
    xyz, normal, colour = (np.concatenate(v) for v in zip(*out))
    return xyz + rng.normal(0, 0.004, xyz.shape), normal, np.clip(colour + rng.normal(0, 0.03, colour.shape), 0, 1)


def turn_matrix(seed):
    """Random rotation."""
    q, r = np.linalg.qr(np.random.default_rng(seed).normal(size=(3, 3)))
    q = q * np.sign(np.diag(r))
    return q if np.linalg.det(q) > 0 else -q


def camera(x, z, yaw, pitch=0.0, y=1.45):
    """Camera to world. yaw 0 looks along -z, 90 along -x; pitch up is positive (degrees)."""
    a, b = np.radians(yaw), np.radians(pitch)
    ry = np.array([[np.cos(a), 0, np.sin(a)], [0, 1, 0], [-np.sin(a), 0, np.cos(a)]])
    rx = np.array([[1, 0, 0], [0, np.cos(b), -np.sin(b)], [0, np.sin(b), np.cos(b)]])
    pose = np.eye(4)
    pose[:3, :3], pose[:3, 3] = ry @ rx, (x, y, z)
    return pose


def picture(pose, k, boxes=BOXES, size=SIZE, busy=False):
    """What a depth camera sees in the test room: colour (uint8) and depth along the camera axis (m). busy: everything has a
    pattern, so photos can be compared."""
    fx, fy, cx, cy, w, h = k
    c, r = np.meshgrid(np.arange(int(w)) + 0.5, np.arange(int(h)) + 0.5)
    d = np.stack([(c - cx) / fx, -(r - cy) / fy, -np.ones_like(c)], -1) @ pose[:3, :3].T
    o = pose[:3, 3]
    with np.errstate(divide="ignore", invalid="ignore"):
        l, ww, hh = size
        far = np.where(d > 0, (np.array([l / 2, hh, ww / 2]) - o) / d, (np.array([-l / 2, 0, -ww / 2]) - o) / d)
        t, side = far.min(-1), far.argmin(-1)                           # inside of the room
        shade = np.choose(side, [(d[..., 0] > 0) * 1.0, 2 + (d[..., 1] > 0), 4 + (d[..., 2] > 0)]).astype(int)
        paint = np.array([(200, 195, 180), (200, 195, 180), (120, 110, 100), (235, 235, 230), (190, 200, 190), (190, 200, 190)])
        rgb = paint[shade].astype(float)
        p = o + d * t[..., None]
        rgb *= (0.9 + 0.1 * ((np.floor(p * 4).sum(-1) % 2) > 0))[..., None]                       # checks, 25 cm
        for x0, z0, x1, z1, y0, y1, colour in boxes.values():
            a, b = (np.array([x0, y0, z0]) - o) / d, (np.array([x1, y1, z1]) - o) / d
            lo, hi = np.minimum(a, b).max(-1), np.maximum(a, b).min(-1)
            hit = (lo < hi) & (lo > 0.02) & (lo < t)
            t = np.where(hit, lo, t)
            rgb[hit] = colour
    if busy:
        dark = np.random.default_rng(3).uniform(0.35, 1.25, 4096)
        for step in (0.11, 0.045):
            c = np.floor((o + d * (t * 0.99999)[..., None]) / step + 1000.5).astype(int)
            rgb *= dark[(c[..., 0] * 73 + c[..., 1] * 179 + c[..., 2] * 283) % 4096][..., None] ** 0.7
    return rgb.clip(0, 255).astype(np.uint8), t.astype(np.float32)


KD = (110.0, 110.0, 60.0, 80.0, 120, 160)                              # depth picture of the test phone
K = (440.0, 440.0, 240.0, 320.0, 480, 640)                             # its photo


def walk(n=60):
    """A short look around the test room: list of poses."""
    out = []
    for i in range(n):
        s = i / n
        x, z = 1.2 * np.cos(2 * np.pi * s), 0.55 + 0.35 * np.sin(2 * np.pi * s)
        out.append(camera(x, z, 720 * s, 25 * np.sin(6 * np.pi * s)))
    return out


def record(folder, poses, size=SIZE, busy=False, noise=0.01, k=K, seed=0, **more):
    """A capture folder, as the phone makes it."""
    import cv2

    from pipeline.live.session import Session, Writer
    rng = np.random.default_rng(seed)
    w = Writer(folder, "phone", "Test room", size, "test", **more)
    for i, p in enumerate(poses):
        rgb = picture(p, k, busy=busy)[0]
        d = picture(p, KD)[1]
        d = (d * (1 + rng.normal(0, noise, d.shape))).astype(np.float32)
        w.add(i * 0.4, p, cv2.imencode(".jpg", rgb[:, :, ::-1])[1].tobytes(), k, d, KD)
    w.close()
    return Session(folder)
