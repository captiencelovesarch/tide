// wake: the sound itself as one bright line, and the light it leaves
// behind drifting away from it.

const float AMP = 0.30;         // a full-scale sample, in screen heights
const float POINTS = 512.0;     // samples across the wave texture

vec2 wave_point(float k) {
    float x = (k + 0.5) / POINTS;
    return vec2(x * res.z, 0.5 + wave_at(x) * AMP);
}

// distance (screen heights) to the wave, as a run of straight pieces
float wave_distance(vec2 uv) {
    vec2 p = vec2(uv.x * res.z, uv.y);
    float k0 = floor(uv.x * POINTS - 0.5);
    float best = 10.0;
    vec2 a = wave_point(k0 - 3.0);
    for (int i = -2; i <= 4; i++) {
        vec2 b = wave_point(k0 + float(i));
        vec2 ab = b - a;
        float t = clamp(dot(p - a, ab) / max(dot(ab, ab), 0.0000001), 0.0, 1.0);
        best = min(best, length(p - a - ab * t));
        a = b;
    }
    return best;
}

vec3 feed(vec2 uv) {
    float dt = clock.z;
    float m = look.x;
    // where this light was a frame ago: nearer the line
    vec2 p = uv - 0.5;
    float spread = 1.0 + (0.22 + 1.3 * beat.x * m) * dt;
    float widen = 1.0 + 0.05 * dt;
    vec3 old = prev_at(vec2(p.x / widen, p.y / spread) + 0.5);
    old *= exp(-dt / 0.85);
    old = max(old - 0.02 * dt, 0.0);
    // it cools from the line's colour toward the second colour as it goes
    float age = 1.0 - exp(-dt * 1.1);
    old = mix(old, luma(old) * 1.6 * mix(col_b.rgb, col_a.rgb, ease(uv.x)), age);

    float px = wave_distance(uv) * res.y;
    float core = 1.0 - smoothstep(0.8, 2.4, px);
    float glow = exp(-px * px / 110.0) * (0.20 + 0.30 * audio.w);
    vec3 ink = mix(col_a.rgb, col_b.rgb, ease(uv.x + 0.25 * sin(clock.x * 0.21)));
    vec3 line = mix(ink, vec3(1.0), 0.30) * core + ink * glow;
    return min(max(old, line), vec3(1.0));
}

vec3 show(vec2 uv) {
    vec3 c = prev_at(uv);
    // never a dead black screen: the cover's darks, deepest behind the line
    float band = exp(-pow((uv.y - 0.5) * 2.6, 2.0));
    c += col_d.rgb * (0.05 + (0.10 + 0.10 * audio.w) * band);
    return c;
}
