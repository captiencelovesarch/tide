// shared by every fullscreen visualizer. bake.py puts this in front of a
// scene file and adds main(). vulkan-style glsl: qsb turns it into the
// glsl, hlsl and metal each system wants.

layout(location = 0) in vec2 v_uv;          // 0..1 across the screen, y up
layout(location = 0) out vec4 frag;

layout(std140, binding = 0) uniform buf {
    mat4 corr;
    vec4 res;       // width px, height px, width / height, 1 / height
    vec4 clock;     // seconds, music-paced seconds, frame seconds, noise seed
    vec4 audio;     // bass, mid, treble, overall level (all 0..1, eased)
    vec4 beat;      // kick 0..1, swell 0..1, spare, slow turn (radians)
    vec4 col_a;     // the cover's main colour
    vec4 col_b;     // its second colour
    vec4 col_c;     // a bright third
    vec4 col_d;     // its darks
    vec4 look;      // motion 0..1, fade 0..1, flip rendered pictures, text cap
    vec4 veil;      // theme background rgb, how much of it sits behind the controls
    vec4 strips;    // top bar height, bottom bar height (in screen heights)
    vec4 box0;      // lyrics or queue pane: x0, y0, x1, y1
    vec4 box1;      // title and artist
    vec4 box2;      // the cover
};

layout(binding = 1) uniform sampler2D spec;     // r level, g falling peak
layout(binding = 2) uniform sampler2D wave;     // r sample, -1..1
layout(binding = 3) uniform sampler2D prev;     // what this scene drew last frame

#define PI 3.14159265
#define TAU 6.28318531

float hash21(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * 0.1031);
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.x + p3.y) * p3.z);
}

vec2 hash22(vec2 p) {
    vec3 p3 = fract(vec3(p.xyx) * vec3(0.1031, 0.1030, 0.0973));
    p3 += dot(p3, p3.yzx + 33.33);
    return fract((p3.xx + p3.yz) * p3.zy);
}

float vnoise(vec2 p) {
    vec2 i = floor(p);
    vec2 f = fract(p);
    vec2 u = f * f * (3.0 - 2.0 * f);
    return mix(mix(hash21(i), hash21(i + vec2(1.0, 0.0)), u.x),
               mix(hash21(i + vec2(0.0, 1.0)), hash21(i + vec2(1.0, 1.0)), u.x), u.y);
}

float fbm(vec2 p) {
    float a = 0.5;
    float s = 0.0;
    for (int i = 0; i < 4; i++) {
        s += a * vnoise(p);
        p = p * 2.03 + vec2(17.1, 9.2);
        a *= 0.5;
    }
    return s / 0.9375;
}

float luma(vec3 c) {
    return dot(c, vec3(0.2126, 0.7152, 0.0722));
}

float ease(float t) {
    t = clamp(t, 0.0, 1.0);
    return t * t * (3.0 - 2.0 * t);
}

// a -> b -> c -> a, round and round
vec3 pal(float t) {
    t = fract(t) * 3.0;
    vec3 c = mix(col_a.rgb, col_b.rgb, ease(t));
    c = mix(c, col_c.rgb, ease(t - 1.0));
    return mix(c, col_a.rgb, ease(t - 2.0));
}

float spec_at(float x) {
    return texture(spec, vec2(clamp(x, 0.0, 1.0), 0.5)).r;
}

float peak_at(float x) {
    return texture(spec, vec2(clamp(x, 0.0, 1.0), 0.5)).g;
}

float wave_at(float x) {
    return texture(wave, vec2(clamp(x, 0.0, 1.0), 0.5)).r;
}

// last frame's picture. a picture the card drew is stored upside down
// everywhere but opengl, which look.z says.
vec3 prev_at(vec2 uv) {
    if (look.z > 0.5)
        uv.y = 1.0 - uv.y;
    return texture(prev, uv).rgb;
}

// screen heights from the middle: y -0.5..0.5, x wider by the aspect
vec2 centred(vec2 uv) {
    return (uv - 0.5) * vec2(res.z, 1.0);
}

vec2 uncentred(vec2 p) {
    return p / vec2(res.z, 1.0) + 0.5;
}

// 1 inside a box, easing to 0 over `feather` screen heights outside it
float box_in(vec2 uv, vec4 b, float feather) {
    if (b.z <= b.x)
        return 0.0;
    vec2 c = (b.xy + b.zw) * 0.5;
    vec2 h = (b.zw - b.xy) * 0.5;
    vec2 d = (abs(uv - c) - h) * vec2(res.z, 1.0);
    return 1.0 - smoothstep(0.0, feather, length(max(d, 0.0)));
}

// the last step of every picture: keep what sits on top of it readable
vec3 finish(vec3 c, vec2 uv) {
    c = clamp(c, 0.0, 1.0);
    // under the lyrics and the title nothing gets brighter than the cap.
    // hue is kept, so a deep blue stays and a bright yellow comes down
    float m = max(box_in(uv, box0, 0.07), box_in(uv, box1, 0.05));
    float l = luma(c);
    float cap = look.w;
    float lim = cap * (1.0 - exp(-l / cap));
    c = mix(c, c * (lim / max(l, 0.0001)), m);
    // a soft shadow around the cover lifts it off the picture
    c *= 1.0 - 0.45 * box_in(uv, box2, 0.045);
    // the theme's own background behind the controls while they are up
    float top = 1.0 - smoothstep(strips.x * 0.7, strips.x * 1.9, 1.0 - uv.y);
    float bot = 1.0 - smoothstep(strips.y * 0.7, strips.y * 1.9, uv.y);
    c = mix(c, veil.rgb, max(top, bot) * veil.a);
    c *= look.y;
    // a grain under one step of 8 bit, so dark gradients don't band
    c += (hash21(uv * res.xy + clock.w) - 0.5) / 255.0;
    return c;
}
