// rush: flying down a tunnel of light. every beat is a push forward.

vec3 feed(vec2 uv) {
    return vec3(0.0);
}

vec3 show(vec2 uv) {
    float m = look.x;
    float kick = beat.x * m;
    vec2 p = centred(uv);
    // the far end wanders a little, so it feels like steering
    p -= 0.06 * m * vec2(sin(clock.x * 0.23), cos(clock.x * 0.17));
    float r = length(p) + 0.0001;
    float sector = fract(atan(p.y, p.x) / TAU + beat.w / TAU);
    // equal steps in log r are equal steps down the tunnel
    float depth = -log(r) * 1.35 + clock.y * 0.55;

    // the spectrum wraps the tunnel, mirrored so the seam never shows
    float around = abs(fract(sector * 2.0) * 2.0 - 1.0);
    float lvl = spec_at(around * 0.82 + 0.02);
    float far = smoothstep(0.015, 0.30, r);

    vec3 c = col_d.rgb * 0.10 * far;
    // rings rushing past, each lit where its frequencies are loud
    float ring = pow(abs(sin(depth * PI * 1.5)), 40.0);
    c += pal(depth * 0.11 + around * 0.30) * ring * (0.12 + 1.25 * lvl) * far;
    // panels on the wall, blinking with the music
    vec2 cell = vec2(floor(sector * 28.0), floor(depth * 2.0));
    float tile = hash21(cell);
    vec2 inside = abs(fract(vec2(sector * 28.0, depth * 2.0)) - 0.5);
    float panel = (1.0 - smoothstep(0.34, 0.44, max(inside.x, inside.y)))
                * smoothstep(0.62, 1.0, tile);
    c += pal(tile + depth * 0.05) * panel * (0.04 + 0.75 * lvl * lvl) * far;

    // stars: thin streaks that stretch when the beat pushes
    float len = 0.10 + 0.10 * audio.w + 0.42 * kick;
    for (int layer = 0; layer < 2; layer++) {
        float fl = float(layer);
        float count = 30.0 + 22.0 * fl;
        vec2 g = vec2(sector * count, depth * (1.3 + 0.6 * fl) + fl * 3.7);
        vec2 f = fract(g);
        vec2 h = hash22(floor(g) + fl * 19.0);
        float across = (f.x - (0.2 + 0.6 * h.x)) / count * TAU * r * res.y;
        float along = f.y - h.y * 0.38;
        float streak = smoothstep(0.0, 0.03, along) * (1.0 - smoothstep(len * 0.25, len, along));
        float star = exp(-across * across / 2.6) * streak * step(0.45, h.y);
        c += mix(vec3(1.0), pal(h.x), 0.45) * star * (0.55 + 0.45 * h.x) * far;
    }

    // the light at the far end breathes with the bass
    c += mix(col_c.rgb, vec3(1.0), 0.35) * exp(-r * r * 110.0) * (0.28 + 0.40 * audio.x);
    c += pal(clock.x * 0.03) * exp(-r * 5.5) * (0.10 + 0.16 * kick);
    return c;
}
