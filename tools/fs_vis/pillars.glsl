// pillars: the spectrum as a row of bars on a dark floor, each with a
// cap that hangs for a moment and falls.

const float BARS = 48.0;
const float FLOOR_Y = 0.24;

float round_box(vec2 p, vec2 half_size, float r) {
    vec2 q = abs(p) - half_size + r;
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

vec3 feed(vec2 uv) {
    return vec3(0.0);
}

vec3 show(vec2 uv) {
    float m = look.x;
    float kick = beat.x * m;
    float max_h = 0.56 * (1.0 + 0.035 * kick);
    vec2 p = vec2(uv.x * res.z, uv.y);
    float margin = 0.035 * res.z;
    float slot = (res.z - 2.0 * margin) / BARS;
    float aa = 0.9 * res.w;

    // the floor mirrors what stands on it, fainter with depth
    float below = step(uv.y, FLOOR_Y);
    float y = mix(p.y, 2.0 * FLOOR_Y - p.y, below);
    float depth = max(FLOOR_Y - p.y, 0.0);
    float mirror = mix(1.0, 0.30 * exp(-depth * 7.0), below);

    // the room: the cover's darks rising off the horizon, a slow haze
    float up = max(uv.y - FLOOR_Y, 0.0);
    vec3 c = col_d.rgb * (0.26 * exp(-up * 3.2) + 0.05);
    float haze = fbm(vec2(p.x * 1.1 + clock.x * 0.02, uv.y * 2.2 - clock.x * 0.03));
    c += pal(p.x * 0.12 + clock.x * 0.01) * haze * haze * (0.05 + 0.16 * audio.w) * exp(-up * 1.6);
    c *= mix(1.0, 0.55, below);

    float fx = (p.x - margin) / slot;
    float i0 = floor(fx);
    vec3 bars = vec3(0.0);
    float glow = 0.0;
    for (int k = -1; k <= 1; k++) {
        float j = i0 + float(k);
        if (j < 0.0 || j >= BARS)
            continue;
        float u = (j + 0.5) / BARS;
        float lvl = spec_at(u);
        float h = max(lvl * max_h, 0.006);
        float cx = margin + (j + 0.5) * slot;
        float hw = slot * 0.34;
        float d = round_box(vec2(p.x - cx, y - FLOOR_Y - h * 0.5),
                            vec2(hw, h * 0.5), min(hw, h * 0.5) * 0.8);
        float body = 1.0 - smoothstep(-aa, aa, d);
        float t = clamp((y - FLOOR_Y) / max_h, 0.0, 1.0);
        vec3 tone = mix(col_a.rgb, col_b.rgb, ease(t * 1.25));
        tone = mix(tone, col_c.rgb, 0.35 * ease((u - 0.5) * 2.0));
        tone *= 0.55 + 0.6 * t + 0.25 * lvl;
        // a lit edge down the middle of each bar
        tone += 0.10 * (1.0 - smoothstep(0.0, hw, abs(p.x - cx)));
        bars = mix(bars, tone, body);
        glow += exp(-max(d, 0.0) * 55.0) * (0.10 + 0.5 * lvl) * (1.0 - body);

        float pk = peak_at(u);
        float py = FLOOR_Y + max(pk * max_h, h) + 0.012;
        float dc = round_box(vec2(p.x - cx, y - py), vec2(hw, 0.0032), 0.003);
        float cap = 1.0 - smoothstep(-aa, aa, dc);
        bars = mix(bars, mix(col_c.rgb, vec3(1.0), 0.45), cap * smoothstep(0.01, 0.05, pk));
    }
    c += (bars + pal(uv.x * 0.6 + 0.1) * glow) * mirror;

    // the horizon: one thin line that warms with the bass
    float line = 1.0 - smoothstep(0.0, 2.5 * res.w, abs(uv.y - FLOOR_Y));
    c += mix(col_a.rgb, col_c.rgb, 0.4) * line * (0.16 + 0.30 * audio.x);
    return c;
}
