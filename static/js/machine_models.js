/* machine_models.js — stylised Three.js models for food-processing machines.
 *
 * One model unit = 1 metre x U (U = 2), matching the existing map_3d.html
 * convention where MACH_SCALE = 0.5 brings it back to metres.
 *
 * Registers window.MachineModels = {
 *   build(d) -> THREE.Group | null,   // d = {style, s, x, z, rot, ...}
 *   styleFor(m) -> styleId,           // m = {name, manufacturer, machine_type}
 *   styles() -> [ids],
 *   footprint(id) -> {w, d, h}        // metres, for layout planning
 * }
 */
(function (global) {
    'use strict';
    var U = 2; // model units per metre

    // ---- shared materials -------------------------------------------------
    function mk(color, o) {
        return new THREE.MeshStandardMaterial(Object.assign({ color: color }, o || {}));
    }
    var MAT = {
        inox: mk(0xd7dde3, { metalness: 0.72, roughness: 0.32 }),
        inoxDark: mk(0xaeb7bf, { metalness: 0.68, roughness: 0.4 }),
        steel: mk(0xb0bec5, { metalness: 0.55, roughness: 0.4 }),
        dark: mk(0x455a64, { metalness: 0.4, roughness: 0.5 }),
        rubber: mk(0x2b2f36, { metalness: 0.25, roughness: 0.75 }),
        white: mk(0xeceff1, { roughness: 0.6 }),
        accent: mk(0x27ae60, { roughness: 0.5 }),
        green: mk(0x2e7d32, { roughness: 0.45, metalness: 0.2 }),
        blue: mk(0x2f7fd0, { metalness: 0.15, roughness: 0.2 }),
        blueBelt: mk(0x2a4fd0, { metalness: 0.1, roughness: 0.6 }),
        glass: mk(0x81d4fa, { transparent: true, opacity: 0.35, roughness: 0.2 }),
        glassBlue: mk(0x2f7fd0, { transparent: true, opacity: 0.42, roughness: 0.18, side: THREE.DoubleSide }),
        yellow: mk(0xf2c31d, { roughness: 0.5, metalness: 0.15 }),
        red: mk(0xc62828, { roughness: 0.45 }),
        screen: mk(0x143d1c, { emissive: 0x1f6b33, emissiveIntensity: 0.4 }),
        pale: mk(0xe8ecef, { metalness: 0.6, roughness: 0.35 })
    };

    // ---- primitive kit (sizes in metres; U converts to model units) -------
    function box(g, w, h, d, x, y, z, m, ry) {
        var mesh = new THREE.Mesh(new THREE.BoxGeometry(w * U, h * U, d * U), m);
        mesh.position.set(x * U, y * U, z * U);
        if (ry) mesh.rotation.y = ry;
        g.add(mesh);
        return mesh;
    }
    function cyl(g, r, h, x, y, z, m, axis) {
        var mesh = new THREE.Mesh(new THREE.CylinderGeometry(r * U, r * U, h * U, 16), m);
        mesh.position.set(x * U, y * U, z * U);
        if (axis === 'x') mesh.rotation.z = Math.PI / 2;
        else if (axis === 'z') mesh.rotation.x = Math.PI / 2;
        g.add(mesh);
        return mesh;
    }
    function cone(g, rTop, rBot, h, x, y, z, m) {
        var mesh = new THREE.Mesh(new THREE.CylinderGeometry(rTop * U, rBot * U, h * U, 20), m);
        mesh.position.set(x * U, y * U, z * U);
        g.add(mesh);
        return mesh;
    }
    function torus(g, r, t, x, y, z, m, ry) {
        var mesh = new THREE.Mesh(new THREE.TorusGeometry(r * U, t * U, 8, 22), m);
        mesh.position.set(x * U, y * U, z * U);
        mesh.rotation.x = Math.PI / 2;
        if (ry) mesh.rotation.y = ry;
        g.add(mesh);
        return mesh;
    }
    /** four legs at the corners of a w x d footprint */
    function legs(g, w, d, h, m, r) {
        var hw = w / 2 - 0.12, hd = d / 2 - 0.12;
        [[-hw, -hd], [hw, -hd], [-hw, hd], [hw, hd]].forEach(function (p) {
            if (r) cyl(g, r, h, p[0], h / 2, p[1], m);
            else box(g, 0.14, h, 0.14, p[0], h / 2, p[1], m);
        });
    }
    function wheels(g, w, d, r, m) {
        var hw = w / 2 - 0.18, hd = d / 2 - 0.14;
        [[-hw, -hd], [hw, -hd], [-hw, hd], [hw, hd]].forEach(function (p) {
            var c = cyl(g, r, 0.11, p[0], r, p[1], m, 'x');
            c.rotation.z = Math.PI / 2;
        });
    }
    /** control box with screen, keypad and emergency stop */
    function panel(g, x, y, z, w, h, m, faceDir) {
        var f = faceDir || 'z';
        box(g, w, h, 0.26, x, y, z, m);
        var dz = (f === 'z') ? 0.14 : 0, dx = (f === 'x') ? 0.14 : 0;
        box(g, w * 0.62, h * 0.42, 0.03, x + dx, y + h * 0.16, z + dz, MAT.dark);
        box(g, w * 0.52, h * 0.32, 0.015, x + dx, y + h * 0.16, z + dz + (f === 'z' ? 0.02 : 0), MAT.glass);
        var by = y - h * 0.22;
        for (var i = 0; i < 3; i++) {
            box(g, 0.075, 0.075, 0.025, x - w * 0.22 + i * 0.11, by, z + dz, MAT.dark);
        }
        // e-stop on a yellow collar
        var esX = x + w * 0.42, esZ = z + (f === 'z' ? 0.16 : 0);
        cyl(g, 0.1, 0.06, esX, y - h * 0.34, esZ, MAT.yellow, 'z');
        cyl(g, 0.072, 0.09, esX, y - h * 0.34, esZ + 0.05, MAT.red, 'z');
    }
    /** horizontal conveyor: frame + belt + side rails + legs */
    function belt(g, len, w, x, y, z, m, railM) {
        box(g, len, 0.1, w, x, y, z, m);
        box(g, len * 0.99, 0.06, w * 0.86, x, y + 0.09, z, MAT.rubber);
        [-1, 1].forEach(function (s) {
            box(g, len, 0.18, 0.05, x, y + 0.16, z + s * w * 0.47, railM || MAT.inox);
        });
        var n = Math.max(2, Math.round(len / 1.2));
        for (var i = 0; i <= n; i++) {
            var lx = x - len / 2 + 0.12 + i * (len - 0.24) / n;
            [-1, 1].forEach(function (s) {
                box(g, 0.09, y, 0.09, lx, y / 2, z + s * w * 0.4, MAT.inoxDark);
            });
        }
    }
    function hopper(g, rTop, rBot, h, x, y, z, m) {
        cone(g, rTop, rBot, h, x, y, z, m);
        torus(g, rTop, 0.05, x, y + h / 2, z, m);
    }

    // ---- registry ---------------------------------------------------------
    var BUILDERS = {};
    function reg(id, fn, fp) {
        BUILDERS[id] = { fn: fn, fp: fp };
    }

    // ============ new machine styles ======================================

    // VEMAG FM250 / MMP 220 hamburger & portion former
    reg('former', function (g) {
        legs(g, 1.5, 1.2, 0.42, MAT.dark, 0.07);
        box(g, 1.5, 1.05, 1.2, 0, 0.95, 0, MAT.inox);
        box(g, 1.56, 0.1, 1.26, 0, 1.5, 0, MAT.inoxDark);
        hopper(g, 0.62, 0.2, 0.72, 0, 1.92, -0.12, MAT.inox);
        // forming head + outfeed plate
        box(g, 0.72, 0.52, 0.62, 0, 1.05, 0.78, MAT.inoxDark);
        box(g, 0.9, 0.05, 0.66, 0, 0.82, 1.22, MAT.inox);
        box(g, 0.9, 0.13, 0.05, 0, 0.89, 1.52, MAT.inox);
        panel(g, -0.86, 1.24, 0.14, 0.62, 0.86, MAT.green, 'x');
        cyl(g, 0.1, 0.16, 0.72, 1.28, 0.42, MAT.inox, 'z');
    }, { w: 1.5, d: 2.2, h: 2.3 });

    // VEMAG VS227 plus sausage linker
    reg('sausage', function (g) {
        legs(g, 1.7, 1.15, 0.44, MAT.dark, 0.08);
        box(g, 1.7, 1.12, 1.15, 0, 1.0, 0, MAT.inox);
        box(g, 1.76, 0.11, 1.21, 0, 1.59, 0, MAT.inoxDark);
        // linking head with handwheel
        box(g, 0.66, 0.72, 0.7, 0, 1.32, 0.86, MAT.inoxDark);
        cyl(g, 0.3, 0.1, 0, 1.45, 1.28, MAT.steel, 'z');
        torus(g, 0.34, 0.045, 0, 1.45, 1.34, MAT.steel);
        // discharge horn
        cone(g, 0.16, 0.26, 0.52, 0, 1.32, 1.62, MAT.inox);
        // film/clipping reel on top
        cyl(g, 0.3, 0.9, 0, 1.98, -0.1, MAT.accent, 'x');
        cyl(g, 0.07, 1.0, 0, 1.98, -0.1, MAT.inoxDark, 'x');
        panel(g, -0.98, 1.3, 0.06, 0.6, 0.82, MAT.green, 'x');
    }, { w: 1.7, d: 2.6, h: 2.2 });

    // VEMAG TM 203 guillotine cutoff
    reg('cutoff', function (g) {
        legs(g, 1.1, 1.0, 0.5, MAT.dark, 0.07);
        box(g, 1.1, 1.05, 1.0, 0, 1.02, 0, MAT.inox);
        // guillotine frame + blade
        box(g, 0.14, 1.15, 0.9, -0.52, 1.85, 0, MAT.inoxDark);
        box(g, 0.14, 1.15, 0.9, 0.52, 1.85, 0, MAT.inoxDark);
        box(g, 1.18, 0.16, 0.9, 0, 2.42, 0, MAT.inoxDark);
        box(g, 0.78, 0.07, 0.72, 0, 1.98, 0, MAT.steel);
        // product track through the blade
        box(g, 1.9, 0.1, 0.5, 0, 1.22, 0, MAT.inox);
        [-1, 1].forEach(function (s) {
            box(g, 1.9, 0.16, 0.05, 0, 1.35, s * 0.27, MAT.inox);
        });
        panel(g, 0.72, 1.6, 0.42, 0.44, 0.62, MAT.dark, 'x');
    }, { w: 1.9, d: 1.1, h: 2.5 });

    // Klipsmachine — Poly-clip class clipper
    reg('clipper', function (g) {
        legs(g, 1.35, 1.15, 0.42, MAT.dark, 0.07);
        box(g, 1.35, 1.18, 1.15, 0, 1.0, 0, MAT.inox);
        box(g, 1.41, 0.1, 1.21, 0, 1.62, 0, MAT.inoxDark);
        // clipping head under a blue hood
        box(g, 0.86, 0.62, 0.82, 0, 1.9, 0.1, MAT.glassBlue);
        box(g, 0.92, 0.08, 0.88, 0, 2.23, 0.1, MAT.inoxDark);
        cyl(g, 0.16, 0.56, 0, 1.9, 0.1, MAT.steel);
        // infeed funnel and outfeed
        cone(g, 0.3, 0.16, 0.46, 0, 1.72, -0.62, MAT.inox);
        box(g, 1.15, 0.08, 0.52, 0, 1.18, 1.02, MAT.inox);
        panel(g, 0.82, 1.42, 0.36, 0.52, 0.76, MAT.green, 'x');
    }, { w: 1.4, d: 2.4, h: 2.3 });

    // TREIF Argon / Argon+ cube cutter
    reg('dicer', function (g) {
        legs(g, 1.6, 1.35, 0.46, MAT.dark, 0.08);
        box(g, 1.6, 1.16, 1.35, 0, 1.02, 0, MAT.pale);
        box(g, 1.66, 0.11, 1.41, 0, 1.63, 0, MAT.inoxDark);
        // loading table + product pusher
        box(g, 1.5, 0.09, 1.0, 0, 1.24, -1.15, MAT.inox);
        [-1, 1].forEach(function (s) {
            box(g, 1.5, 0.2, 0.05, 0, 1.39, -1.15 + s * 0.5, MAT.inox);
        });
        box(g, 0.34, 0.66, 0.9, 0, 1.6, -0.78, MAT.inoxDark);
        // cutting box + hood
        box(g, 1.18, 0.72, 1.1, 0, 2.1, 0.12, MAT.pale);
        box(g, 1.24, 0.09, 1.16, 0, 2.5, 0.12, MAT.inoxDark);
        // discharge chute
        box(g, 0.7, 0.08, 0.78, 0, 1.36, 1.28, MAT.inox);
        box(g, 0.7, 0.17, 0.05, 0, 1.48, 1.64, MAT.inox);
        panel(g, -0.94, 1.66, 0.42, 0.58, 0.82, MAT.green, 'x');
    }, { w: 1.6, d: 3.4, h: 2.6 });

    // MHS PCE70/21KS slicer / Nock MBC 330 breaking machine
    reg('slicer', function (g) {
        legs(g, 1.35, 1.05, 0.44, MAT.dark, 0.07);
        box(g, 1.35, 1.12, 1.05, 0, 1.0, 0, MAT.pale);
        box(g, 1.41, 0.1, 1.11, 0, 1.59, 0, MAT.inoxDark);
        // cutting chamber with transparent guard
        box(g, 1.1, 0.78, 0.9, 0, 1.94, 0.06, MAT.glassBlue);
        box(g, 1.16, 0.08, 0.96, 0, 2.36, 0.06, MAT.inoxDark);
        // circular blade
        cyl(g, 0.4, 0.045, 0, 1.98, 0.06, MAT.steel, 'z');
        // infeed tray and outfeed belt
        box(g, 1.05, 0.08, 0.72, 0, 1.3, -0.92, MAT.inox);
        box(g, 1.2, 0.09, 0.62, 0, 1.12, 0.98, MAT.inox);
        box(g, 1.2, 0.055, 0.54, 0, 1.19, 0.98, MAT.rubber);
        panel(g, -0.8, 1.5, 0.36, 0.54, 0.78, MAT.green, 'x');
    }, { w: 1.35, d: 2.6, h: 2.4 });

    // F.P.M. ST 700 band saw
    reg('saw', function (g) {
        var w = 1.15, d = 1.25;
        legs(g, w, d, 0.52, MAT.dark, 0.09);
        box(g, w, 0.28, d, 0, 0.66, 0, MAT.pale);           // base cabinet
        box(g, w * 0.98, 0.08, d * 0.98, 0, 0.84, 0, MAT.inoxDark);
        // two vertical columns and the saw housing
        [-1, 1].forEach(function (s) {
            box(g, 0.17, 1.55, 0.17, s * (w / 2 - 0.12), 1.7, 0, MAT.pale);
        });
        box(g, w * 0.98, 0.5, d * 0.62, 0, 2.28, -0.12, MAT.pale);   // upper housing
        box(g, w * 0.98, 0.1, d * 0.66, 0, 2.55, -0.12, MAT.inoxDark);
        // work table with blade slot
        box(g, w * 0.92, 0.09, d * 0.9, 0, 1.24, 0.06, MAT.inox);
        box(g, 0.04, 0.36, 0.5, 0, 1.4, 0.06, MAT.dark);      // blade slot guide
        // blade wheels hinted as discs behind the housing
        cyl(g, 0.31, 0.06, 0, 1.75, -0.34, MAT.dark, 'z');
        cyl(g, 0.31, 0.06, 0, 2.16, -0.34, MAT.dark, 'z');
        // blade handle / guard
        box(g, 0.12, 0.72, 0.1, w / 2 - 0.2, 1.72, 0.44, MAT.inoxDark);
        panel(g, -0.68, 1.62, 0.3, 0.42, 0.6, MAT.dark, 'x');
    }, { w: 1.15, d: 1.25, h: 2.6 });

    // Boldt industrial meat mincer
    reg('grinder', function (g) {
        legs(g, 1.25, 1.05, 0.5, MAT.dark, 0.08);
        box(g, 1.25, 0.95, 1.05, 0, 0.98, 0, MAT.inox);
        box(g, 1.31, 0.1, 1.11, 0, 1.48, 0, MAT.inoxDark);
        // feed tray + worm housing + mincing head
        box(g, 1.15, 0.1, 0.8, 0, 1.36, -0.62, MAT.inox);
        box(g, 1.15, 0.22, 0.05, 0, 1.5, -1.0, MAT.inox);
        cyl(g, 0.31, 0.92, 0, 1.52, 0.16, MAT.inoxDark, 'z');
        cyl(g, 0.37, 0.16, 0, 1.52, 0.66, MAT.steel, 'z');
        cyl(g, 0.29, 0.06, 0, 1.52, 0.78, MAT.dark, 'z');    // perforated plate
        torus(g, 0.37, 0.05, 0, 1.52, 0.7, MAT.inox);
        // motor block behind
        box(g, 0.78, 0.72, 0.72, 0, 1.5, -0.62, MAT.inoxDark);
        panel(g, -0.78, 1.34, 0.24, 0.46, 0.64, MAT.green, 'x');
    }, { w: 1.25, d: 1.9, h: 2.0 });

    // Günther vacuum tumbler — horizontal drum on a frame
    reg('tumbler', function (g) {
        var R = 0.78, L = 1.9;
        // frame
        [-1, 1].forEach(function (s) {
            box(g, 0.22, 1.15, 0.22, s * 0.82, 0.58, -0.62, MAT.pale);
            box(g, 0.22, 1.15, 0.22, s * 0.82, 0.58, 0.62, MAT.pale);
        });
        box(g, 1.95, 0.18, 1.62, 0, 1.14, 0, MAT.inoxDark);
        wheels(g, 1.95, 1.62, 0.18, MAT.rubber);
        // drum
        var drum = cyl(g, R, L, 0, 1.82, 0, MAT.inox, 'z');
        drum.rotation.x = Math.PI / 2;
        torus(g, R + 0.03, 0.055, 0, 1.82, -L / 2 + 0.16, MAT.inoxDark);
        torus(g, R + 0.03, 0.055, 0, 1.82, L / 2 - 0.16, MAT.inoxDark);
        // loading hatch on the drum
        box(g, 0.82, 0.1, 0.72, 0, 2.55, 0, MAT.inoxDark);
        // vacuum pump + motor behind
        cyl(g, 0.26, 0.62, 0, 1.62, -1.28, MAT.dark, 'z');
        box(g, 0.62, 0.52, 0.56, 0.72, 1.62, -1.28, MAT.inoxDark);
        panel(g, -1.02, 1.62, 0.82, 0.56, 0.82, MAT.green, 'x');
    }, { w: 2.0, d: 3.2, h: 2.7 });

    // Rühle MPR 220 mixer / tumbler / marinator
    reg('mixer', function (g) {
        legs(g, 1.3, 1.25, 0.46, MAT.dark, 0.08);
        box(g, 1.3, 1.02, 1.25, 0, 0.95, 0, MAT.inox);
        box(g, 1.36, 0.1, 1.31, 0, 1.49, 0, MAT.inoxDark);
        // tilted mixing bowl
        var bowl = cone(g, 0.72, 0.34, 0.78, 0, 1.92, 0, MAT.inox);
        bowl.rotation.x = -0.34;
        torus(g, 0.72, 0.05, 0, 2.28, -0.13, MAT.inoxDark);
        // lid
        var lid = cyl(g, 0.74, 0.07, 0, 2.36, -0.16, MAT.glass);
        lid.rotation.x = -0.34;
        // vacuum pump block + discharge
        box(g, 0.52, 0.46, 0.5, -0.78, 1.68, -0.5, MAT.inoxDark);
        cyl(g, 0.13, 0.5, 0.62, 1.28, 0.34, MAT.inox, 'x');
        panel(g, 0.78, 1.4, 0.42, 0.5, 0.72, MAT.green, 'x');
    }, { w: 1.3, d: 1.5, h: 2.5 });

    // hydraulic scissor lift (Günther / Seydelmann bowl-cutter lift)
    reg('lift', function (g) {
        box(g, 1.15, 0.16, 1.05, 0, 0.14, 0, MAT.inoxDark);   // base plate
        wheels(g, 1.15, 1.05, 0.16, MAT.rubber);
        // scissor arms
        [-1, 1].forEach(function (s) {
            var arm = box(g, 0.13, 1.25, 0.13, s * 0.32, 0.72, 0, MAT.pale);
            arm.rotation.z = s * 0.42;
        });
        cyl(g, 0.09, 0.9, 0, 0.72, 0, MAT.inoxDark, 'x');     // pivot pin
        // hydraulic ram
        var ram = cyl(g, 0.08, 0.82, 0, 0.66, 0.22, MAT.steel);
        ram.rotation.z = 0.55;
        // top platform with a lip
        box(g, 1.12, 0.11, 1.02, 0, 1.36, 0, MAT.inox);
        [-1, 1].forEach(function (s) {
            box(g, 1.12, 0.16, 0.05, 0, 1.47, s * 0.5, MAT.inox);
        });
        // push handle
        box(g, 0.1, 0.1, 0.86, -0.62, 1.42, 0, MAT.inoxDark);
        box(g, 0.1, 0.72, 0.1, -0.62, 1.78, -0.38, MAT.inoxDark);
        box(g, 0.1, 0.72, 0.1, -0.62, 1.78, 0.38, MAT.inoxDark);
    }, { w: 1.15, d: 1.1, h: 1.6 });

    // vacuum packer: Cretel VA 620 double chamber / Henkelman Polar 80
    reg('vacuum', function (g) {
        var dbl = g.userData && g.userData.variant === 'double';
        var W = dbl ? 2.0 : 1.15, D = dbl ? 1.15 : 0.95, H = 1.02;
        legs(g, W, D, 0.42, MAT.dark, 0.08);
        box(g, W, H, D, 0, 0.42 + H / 2, 0, MAT.inox);
        box(g, W + 0.06, 0.1, D + 0.06, 0, 0.42 + H + 0.05, 0, MAT.inoxDark);
        // chamber wells
        var wells = dbl ? [-W / 4, W / 4] : [0];
        wells.forEach(function (x) {
            box(g, W * (dbl ? 0.42 : 0.78), 0.06, D * 0.72, x, 0.42 + H + 0.11, 0, MAT.dark);
            box(g, W * (dbl ? 0.4 : 0.74), 0.2, D * 0.68, x, 0.42 + H - 0.02, 0, MAT.inoxDark);
        });
        // hinged lid (flat stainless) shown raised
        var lid = box(g, W * 0.96, 0.09, D * 0.92, 0, 0.42 + H + 0.62, -D * 0.42, MAT.inox);
        lid.rotation.x = -1.05;
        box(g, W * 0.96, 0.05, D * 0.12, 0, 0.42 + H + 0.32, -D * 0.52, MAT.glass);
        panel(g, W / 2 - 0.02, 0.42 + H * 0.72, D / 2 + 0.02, dbl ? 0.72 : 0.56, 0.66, MAT.green, 'x');
    }, { w: 2.0, d: 1.15, h: 2.1 });

    // ProSeal GT-class tray sealer
    reg('trayseal', function (g) {
        legs(g, 1.55, 1.35, 0.46, MAT.dark, 0.08);
        box(g, 1.55, 1.12, 1.35, 0, 1.02, 0, MAT.inox);
        box(g, 1.61, 0.1, 1.41, 0, 1.61, 0, MAT.inoxDark);
        // sealing head / hood
        box(g, 1.24, 0.72, 1.12, 0, 2.02, 0, MAT.inox);
        box(g, 1.3, 0.1, 1.18, 0, 2.42, 0, MAT.inoxDark);
        box(g, 1.02, 0.34, 0.02, 0, 2.02, 0.58, MAT.glass);
        // film reel over the head
        cyl(g, 0.28, 1.05, 0, 2.72, -0.3, MAT.accent, 'x');
        cyl(g, 0.07, 1.15, 0, 2.72, -0.3, MAT.inoxDark, 'x');
        // infeed and outfeed conveyors
        belt(g, 1.35, 0.72, 0, 1.12, -1.36, MAT.inox);
        belt(g, 1.35, 0.72, 0, 1.12, 1.36, MAT.inox);
        panel(g, 0.92, 1.58, 0.42, 0.56, 0.8, MAT.green, 'x');
    }, { w: 1.6, d: 4.0, h: 2.9 });

    // ILPRA PENTA 2100 / Pentavac VFFS bagger
    reg('vffs', function (g) {
        box(g, 1.25, 1.55, 1.15, 0, 0.82, 0, MAT.pale);
        box(g, 1.31, 0.11, 1.21, 0, 1.62, 0, MAT.inoxDark);
        wheels(g, 1.25, 1.15, 0.15, MAT.rubber);
        // forming tube + shoulder
        cone(g, 0.42, 0.3, 0.62, 0, 1.96, 0, MAT.inox);
        cyl(g, 0.3, 0.58, 0, 2.42, 0, MAT.inox);
        torus(g, 0.3, 0.05, 0, 2.7, 0, MAT.inoxDark);
        // film reel on a back stand
        box(g, 0.14, 1.5, 0.14, 0, 2.2, -0.86, MAT.inoxDark);
        box(g, 0.14, 1.5, 0.14, 0, 2.2, -1.16, MAT.inoxDark);
        cyl(g, 0.42, 1.05, 0, 2.82, -1.01, MAT.glass, 'x');
        cyl(g, 0.08, 1.16, 0, 2.82, -1.01, MAT.inoxDark, 'x');
        // sealing jaws
        box(g, 0.86, 0.26, 0.34, 0, 1.42, 0, MAT.inoxDark);
        box(g, 0.86, 0.2, 0.3, 0, 1.16, 0, MAT.inoxDark);
        // discharge
        box(g, 0.62, 0.07, 0.62, 0, 0.86, 0.62, MAT.inox);
        panel(g, 0.76, 1.5, 0.36, 0.5, 0.76, MAT.green, 'x');
    }, { w: 1.3, d: 2.4, h: 3.0 });

    // VWS Octopus MAX print & apply labeler
    reg('labeler', function (g) {
        // post + arm over the line
        box(g, 0.2, 2.05, 0.2, 0, 1.03, 0, MAT.pale);
        box(g, 1.15, 0.16, 0.2, 0.52, 2.02, 0, MAT.pale);
        // label reel
        cyl(g, 0.36, 0.22, 0.98, 2.24, 0, MAT.white, 'x');
        cyl(g, 0.09, 0.28, 0.98, 2.24, 0, MAT.inoxDark, 'x');
        // applicator head
        box(g, 0.34, 0.52, 0.42, 1.06, 1.72, 0, MAT.pale);
        box(g, 0.26, 0.1, 0.34, 1.06, 1.42, 0, MAT.rubber);
        // small control box
        box(g, 0.42, 0.56, 0.24, -0.12, 1.62, 0, MAT.dark);
        box(g, 0.3, 0.2, 0.02, -0.12, 1.74, 0.13, MAT.glass);
        cyl(g, 0.07, 0.06, -0.12, 1.42, 0.13, MAT.red, 'z');
        // base plate
        box(g, 0.62, 0.1, 0.62, 0, 0.05, 0, MAT.inoxDark);
    }, { w: 1.3, d: 0.7, h: 2.3 });

    // LOMA MD304 / IQ4 metal detector over a conveyor
    reg('detector', function (g) {
        // conveyor through the aperture
        belt(g, 2.5, 0.62, 0, 0.92, 0, MAT.inox);
        // detector portal
        var W = 1.25, H = 0.78, T = 0.62;
        box(g, T, 0.2, W, 0, 0.92 + H + 0.12, 0, MAT.pale);           // top beam
        [-1, 1].forEach(function (s) {
            box(g, T, H + 0.24, 0.2, 0, 0.92 + (H + 0.24) / 2, s * (W / 2 - 0.1), MAT.pale);
        });
        box(g, T + 0.04, 0.16, W + 0.06, 0, 0.92 + 0.06, 0, MAT.inoxDark); // lower beam
        // control head on the side
        box(g, 0.5, 0.62, 0.36, 0, 1.62, W / 2 + 0.12, MAT.pale);
        box(g, 0.34, 0.26, 0.02, 0, 1.72, W / 2 + 0.31, MAT.glass);
        for (var i = 0; i < 3; i++) {
            box(g, 0.07, 0.07, 0.025, -0.12 + i * 0.1, 1.5, W / 2 + 0.31, MAT.dark);
        }
        cyl(g, 0.075, 0.05, 0.16, 1.44, W / 2 + 0.31, MAT.red, 'z');
        // brand strip
        box(g, 0.02, 0.16, W * 0.6, T / 2 + 0.01, 0.92 + H + 0.12, 0, MAT.accent);
    }, { w: 1.4, d: 2.6, h: 1.9 });

    // RATIONAL iCombiPro combi-steamer (6-1/1 and 10-1/1)
    reg('oven', function (g) {
        var big = g.userData && g.userData.variant === 'big';
        var W = big ? 0.87 : 0.87, D = big ? 0.84 : 0.84, H = big ? 1.04 : 0.84;
        var y0 = 0.06;
        // cabinet
        box(g, W, H, D, 0, y0 + H / 2, 0, MAT.inox);
        box(g, W + 0.03, 0.07, D + 0.03, 0, y0 + H + 0.035, 0, MAT.inoxDark);
        // feet
        [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(function (p) {
            cyl(g, 0.045, 0.06, p[0] * (W / 2 - 0.09), 0.03, p[1] * (D / 2 - 0.09), MAT.dark);
        });
        // glass door with a handle
        box(g, W * 0.82, H * 0.62, 0.03, -0.04, y0 + H * 0.5, D / 2 + 0.015, MAT.glass);
        box(g, W * 0.86, H * 0.66, 0.025, -0.04, y0 + H * 0.5, D / 2, MAT.dark);
        box(g, 0.05, H * 0.5, 0.07, W / 2 - 0.06, y0 + H * 0.5, D / 2 + 0.06, MAT.inoxDark);
        // control panel on the right column
        box(g, W * 0.2, H * 0.78, 0.035, W / 2 - 0.11, y0 + H * 0.52, D / 2 + 0.015, MAT.dark);
        box(g, W * 0.15, H * 0.3, 0.012, W / 2 - 0.11, y0 + H * 0.66, D / 2 + 0.035, MAT.glass);
        for (var r = 0; r < 3; r++) {
            for (var c = 0; c < 3; c++) {
                box(g, 0.035, 0.035, 0.012, W / 2 - 0.15 + c * 0.045, y0 + H * 0.42 - r * 0.045, D / 2 + 0.035, MAT.inoxDark);
            }
        }
        cyl(g, 0.05, 0.035, W / 2 - 0.11, y0 + H * 0.22, D / 2 + 0.035, MAT.red, 'z');
        // rack trolley handle hint on top
        box(g, W * 0.86, 0.05, 0.05, 0, y0 + H + 0.1, -D / 2 + 0.06, MAT.inoxDark);
    }, { w: 0.9, d: 0.85, h: 1.0 });

    // CES IQF freezer tunnel
    reg('freezer', function (g) {
        var L = 4.0, W = 3.0, H = 2.2;
        box(g, L, H, W, 0, H / 2 + 0.12, 0, MAT.pale);
        box(g, L + 0.08, 0.14, W + 0.08, 0, H + 0.19, 0, MAT.inoxDark);
        box(g, L + 0.08, 0.14, W + 0.08, 0, 0.07, 0, MAT.inoxDark);
        // insulation panel seams
        for (var i = -1; i <= 1; i++) {
            box(g, 0.035, H - 0.16, 0.035, i * L / 3, H / 2 + 0.12, W / 2 + 0.01, MAT.inoxDark);
            box(g, 0.035, H - 0.16, 0.035, i * L / 3, H / 2 + 0.12, -W / 2 - 0.01, MAT.inoxDark);
        }
        // infeed / outfeed conveyors through the ends
        belt(g, 1.7, 1.15, -L / 2 - 0.85, 1.02, 0, MAT.inox);
        belt(g, 1.7, 1.15, L / 2 + 0.85, 1.02, 0, MAT.inox);
        // access door + control panel on the long side
        box(g, 1.15, 1.85, 0.08, -L / 4, 1.05, W / 2 + 0.05, MAT.inoxDark);
        box(g, 1.05, 1.72, 0.03, -L / 4, 1.05, W / 2 + 0.1, MAT.glass);
        box(g, 0.07, 0.62, 0.07, -L / 4 + 0.5, 1.15, W / 2 + 0.14, MAT.inox);
        panel(g, L / 4, 1.5, W / 2 + 0.08, 0.95, 1.15, MAT.dark, 'z');
    }, { w: 4.0, d: 3.0, h: 2.4 });

    // DYNACO D-313 high-speed roll-up door
    reg('door', function (g) {
        var W = 2.6, H = 3.2;
        [-1, 1].forEach(function (s) {
            box(g, 0.34, H, 0.32, s * W / 2, H / 2, 0, MAT.pale);
        });
        box(g, W + 0.68, 0.72, 0.55, 0, H + 0.36, 0, MAT.pale);   // roll housing
        cyl(g, 0.32, W + 0.3, 0, H + 0.34, 0, MAT.dark, 'x');     // rolled curtain
        // half-lifted curtain
        box(g, W - 0.1, 1.25, 0.07, 0, H - 0.62, 0, MAT.accent);
        box(g, W - 0.1, 0.12, 0.1, 0, H - 1.24, 0, MAT.yellow);
        // side guides + control box
        [-1, 1].forEach(function (s) {
            box(g, 0.1, H, 0.12, s * (W / 2 - 0.06), H / 2, 0, MAT.inoxDark);
        });
        box(g, 0.42, 0.62, 0.3, W / 2 + 0.42, 1.35, 0.18, MAT.dark);
        box(g, 0.28, 0.2, 0.02, W / 2 + 0.42, 1.48, 0.34, MAT.glass);
        cyl(g, 0.075, 0.05, W / 2 + 0.42, 1.16, 0.34, MAT.red, 'z');
    }, { w: 3.3, d: 0.6, h: 3.7 });

    // Verbufa VSP-1 brine injector / tenderiser
    reg('injector', function (g) {
        legs(g, 1.35, 1.2, 0.46, MAT.dark, 0.08);
        box(g, 1.35, 1.05, 1.2, 0, 0.98, 0, MAT.inox);
        box(g, 1.41, 0.1, 1.26, 0, 1.53, 0, MAT.inoxDark);
        // needle beam over the belt
        belt(g, 1.5, 0.72, 0, 1.12, 0, MAT.inox);
        box(g, 1.3, 0.42, 0.66, 0, 1.98, 0, MAT.inoxDark);
        box(g, 1.34, 0.07, 0.7, 0, 2.22, 0, MAT.inox);
        for (var i = -3; i <= 3; i++) {
            cyl(g, 0.035, 0.42, i * 0.17, 1.72, 0, MAT.steel);
        }
        // brine tank + pump
        box(g, 0.62, 0.62, 0.62, -1.02, 0.82, 0, MAT.inox);
        cyl(g, 0.14, 0.32, -1.02, 1.3, 0, MAT.inoxDark);
        cyl(g, 0.06, 0.7, -0.6, 1.55, 0, MAT.inox, 'x');
        panel(g, 0.82, 1.55, 0.42, 0.52, 0.78, MAT.green, 'x');
    }, { w: 1.35, d: 2.6, h: 2.3 });

    // steam-heated rack ovens (Handtmann 'Bakken', offline)
    reg('ovenbak', function (g) {
        box(g, 1.35, 1.95, 1.15, 0, 1.02, 0, MAT.inox);
        box(g, 1.41, 0.11, 1.21, 0, 2.03, 0, MAT.inoxDark);
        wheels(g, 1.35, 1.15, 0.14, MAT.rubber);
        // double doors with windows and handles
        [-1, 1].forEach(function (s) {
            box(g, 0.62, 1.55, 0.06, s * 0.33, 1.08, 0.59, MAT.inoxDark);
            box(g, 0.46, 0.92, 0.02, s * 0.33, 1.22, 0.63, MAT.glass);
            box(g, 0.05, 0.5, 0.06, s * 0.06, 1.08, 0.68, MAT.inox);
        });
        // steam manifold on top
        cyl(g, 0.11, 1.15, 0, 2.22, 0, MAT.inoxDark, 'x');
        [-1, 1].forEach(function (s) {
            cyl(g, 0.07, 0.36, s * 0.42, 2.42, 0, MAT.steel);
        });
        box(g, 0.46, 0.56, 0.24, 0.78, 1.62, 0.52, MAT.dark);
        box(g, 0.3, 0.2, 0.02, 0.78, 1.72, 0.65, MAT.glass);
    }, { w: 1.35, d: 1.15, h: 2.5 });

    // generic stainless control cabinet — the fallback body
    reg('cabinet', function (g) {
        box(g, 1.3, 1.1, 0.9, 0, 0.55 + 0.42, 0, MAT.inox);
        box(g, 1.36, 0.1, 0.96, 0, 1.52, 0, MAT.inoxDark);
        legs(g, 1.3, 0.9, 0.42, MAT.dark, 0.06);
        box(g, 0.55, 0.42, 0.05, 0, 1.18, 0.46, MAT.dark);
        box(g, 0.42, 0.26, 0.02, 0, 1.22, 0.5, MAT.glass);
        box(g, 1.32, 0.12, 0.92, 0, 0.62, 0, MAT.accent);
    }, { w: 1.3, d: 0.95, h: 1.6 });

    // Bandall BA32 banding machine — band reel over a product arch
    reg('bander', function (g) {
        box(g, 1.15, 0.72, 0.82, 0, 0.36 + 0.06, 0, MAT.pale);
        box(g, 1.21, 0.09, 0.88, 0, 0.78, 0, MAT.inoxDark);
        wheels(g, 1.15, 0.82, 0.13, MAT.rubber);
        // arch the product passes under
        [-1, 1].forEach(function (s) {
            box(g, 0.12, 0.95, 0.12, s * 0.36, 1.28, 0, MAT.inox);
        });
        box(g, 0.84, 0.12, 0.12, 0, 1.76, 0, MAT.inox);
        // band reel + feed arm
        cyl(g, 0.3, 0.16, 0, 2.12, -0.16, MAT.white, 'x');
        cyl(g, 0.08, 0.22, 0, 2.12, -0.16, MAT.inoxDark, 'x');
        box(g, 0.1, 0.42, 0.1, 0, 1.94, -0.02, MAT.inoxDark);
        // sealing head + touch panel
        box(g, 0.34, 0.34, 0.3, 0, 1.28, 0.28, MAT.inoxDark);
        box(g, 0.5, 0.62, 0.22, 0.62, 1.16, 0.34, MAT.dark);
        box(g, 0.36, 0.3, 0.02, 0.62, 1.28, 0.46, MAT.glass);
        cyl(g, 0.07, 0.05, 0.62, 0.96, 0.46, MAT.red, 'z');
    }, { w: 1.2, d: 0.9, h: 2.3 });

    // ============ ported from map_3d.html inline fallback ==================
    // filler / wrapper / compressor / ishida / conveyor / ypsilon / incline.
    // Raw THREE numbers stay in model units (2 per metre) exactly as they
    // were inline, so the rendered size is unchanged (MACH_SCALE = 0.5).

    // VEMAG HP30E (Vulbus): конус-воронка, наклонная крыша, панель с экраном
    // в зелёной рамке, выпуск с фланцем слева, манометр, вентиль, лоток
    reg('filler', function (g) {
        var steel = MAT.steel, dark = MAT.dark;
        var green = MAT.green, white = MAT.white;
        [[-0.95, -0.7], [0.95, -0.7], [-0.95, 0.7], [0.95, 0.7]].forEach(function (p) {
            var leg = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.11, 0.38, 10), dark);
            leg.position.set(p[0], 0.19, p[1]); g.add(leg);
        });
        var body = new THREE.Mesh(new THREE.BoxGeometry(2.2, 1.55, 1.7), steel);
        body.position.y = 1.15; g.add(body);
        var slope = new THREE.Mesh(new THREE.BoxGeometry(2.12, 0.18, 1.3), steel);
        slope.position.set(0, 2.0, 0.12);
        slope.rotation.x = -0.32; g.add(slope);
        var hop = new THREE.Mesh(new THREE.CylinderGeometry(1.1, 0.32, 1.25, 26), steel);
        hop.position.set(0, 2.9, -0.15); g.add(hop);
        var rim = new THREE.Mesh(new THREE.TorusGeometry(1.1, 0.055, 8, 26), steel);
        rim.position.set(0, 3.52, -0.15); rim.rotation.x = Math.PI / 2; g.add(rim);
        var neck = new THREE.Mesh(new THREE.CylinderGeometry(0.3, 0.35, 0.5, 16), dark);
        neck.position.set(0, 2.1, -0.15); g.add(neck);
        var pan = new THREE.Mesh(new THREE.BoxGeometry(1.02, 0.8, 0.09), green);
        pan.position.set(-0.42, 1.45, 0.9); g.add(pan);
        var scr = new THREE.Mesh(new THREE.BoxGeometry(0.58, 0.52, 0.03), dark);
        scr.position.set(-0.6, 1.45, 0.96); g.add(scr);
        var glow = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.44, 0.015), MAT.screen);
        glow.position.set(-0.6, 1.45, 0.975); g.add(glow);
        for (var rx = 0; rx < 3; rx++) for (var ry = 0; ry < 3; ry++) {
            var key = new THREE.Mesh(new THREE.BoxGeometry(0.085, 0.085, 0.03), dark);
            key.position.set(-0.12 + rx * 0.125, 1.66 - ry * 0.125, 0.96);
            g.add(key);
        }
        var stick = new THREE.Mesh(new THREE.CylinderGeometry(0.06, 0.06, 0.05, 10), dark);
        stick.rotation.x = Math.PI / 2;
        stick.position.set(-0.12, 1.22, 0.96); g.add(stick);
        var gauge = new THREE.Mesh(new THREE.CylinderGeometry(0.15, 0.15, 0.09, 16), dark);
        gauge.rotation.x = Math.PI / 2;
        gauge.position.set(0.32, 1.78, 0.92); g.add(gauge);
        var face = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.12, 0.02, 16), white);
        face.rotation.x = Math.PI / 2;
        face.position.set(0.32, 1.78, 0.975); g.add(face);
        var tube = new THREE.Mesh(new THREE.CylinderGeometry(0.17, 0.17, 1.35, 14), steel);
        tube.rotation.z = Math.PI / 2;
        tube.position.set(-1.75, 1.62, 0.15); g.add(tube);
        var collar = new THREE.Mesh(new THREE.CylinderGeometry(0.3, 0.3, 0.16, 16), dark);
        collar.rotation.z = Math.PI / 2;
        collar.position.set(-1.25, 1.62, 0.15); g.add(collar);
        var flare = new THREE.Mesh(new THREE.CylinderGeometry(0.42, 0.2, 0.32, 18), steel);
        flare.rotation.z = Math.PI / 2;
        flare.position.set(-2.5, 1.62, 0.15); g.add(flare);
        var lip = new THREE.Mesh(new THREE.TorusGeometry(0.42, 0.06, 8, 20), steel);
        lip.position.set(-2.68, 1.62, 0.15); lip.rotation.y = Math.PI / 2; g.add(lip);
        var lever = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.42, 0.1), white);
        lever.position.set(-2.45, 1.18, 0.15); g.add(lever);
        var valve = new THREE.Mesh(new THREE.CylinderGeometry(0.11, 0.11, 0.22, 12), green);
        valve.position.set(0.85, 2.1, 0.45); g.add(valve);
        var valveKnob = new THREE.Mesh(new THREE.BoxGeometry(0.3, 0.09, 0.09), green);
        valveKnob.position.set(0.85, 2.26, 0.45); g.add(valveKnob);
        var handle = new THREE.Mesh(new THREE.BoxGeometry(0.6, 0.2, 0.18), white);
        handle.position.set(-0.75, 0.95, 0.92); g.add(handle);
        var tray = new THREE.Mesh(new THREE.BoxGeometry(1.15, 0.07, 0.8), steel);
        tray.position.set(0.95, 0.62, 0.72); g.add(tray);
        var trayLip = new THREE.Mesh(new THREE.BoxGeometry(1.15, 0.16, 0.06), steel);
        trayLip.position.set(0.95, 0.72, 1.1); g.add(trayLip);
        for (var hx = 0; hx < 5; hx++) for (var hz = 0; hz < 3; hz++) {
            var hole = new THREE.Mesh(new THREE.CylinderGeometry(0.055, 0.055, 0.02, 8), dark);
            hole.position.set(0.52 + hx * 0.21, 0.665, 0.48 + hz * 0.22);
            g.add(hole);
        }
        var badge = new THREE.Mesh(new THREE.BoxGeometry(0.72, 0.24, 0.03), white);
        badge.position.set(0.62, 1.35, 0.87); g.add(badge);
    }, { w: 2.4, d: 1.1, h: 1.8 });

    // Упаковочный автомат (wrapper): корпус, подающая лента, рулон плёнки
    reg('wrapper', function (g) {
        var steel = MAT.steel, dark = MAT.dark;
        var body = new THREE.Mesh(new THREE.BoxGeometry(4.2, 1.5, 1.7), steel);
        body.position.y = 1.55; g.add(body);
        var belt = new THREE.Mesh(new THREE.BoxGeometry(3.2, 0.16, 0.9), dark);
        belt.position.set(0, 1.35, 1.15); g.add(belt);
        var leg1 = new THREE.Mesh(new THREE.BoxGeometry(0.16, 1.3, 0.16), dark);
        leg1.position.set(1.4, 0.65, 1.15); g.add(leg1);
        var leg2 = leg1.clone(); leg2.position.x = -1.4; g.add(leg2);
        var reel = new THREE.Mesh(new THREE.CylinderGeometry(0.75, 0.75, 1.4, 20), MAT.accent);
        reel.rotation.x = Math.PI / 2;
        reel.position.set(0, 2.85, -0.2); g.add(reel);
        var hood = new THREE.Mesh(new THREE.BoxGeometry(2.6, 0.7, 1.6), MAT.glass);
        hood.position.set(0.4, 2.2, 0.2); g.add(hood);
    }, { w: 2.1, d: 1.3, h: 1.8 });

    // Компрессор: синий металлический шкаф — источник всех труб на фабрике
    reg('compressor', function (g) {
        var steel = MAT.steel, dark = MAT.dark;
        var blue = mk(0x2b5f9e, { metalness: 0.55, roughness: 0.45 });
        var blueDark = mk(0x1d4170, { metalness: 0.5, roughness: 0.5 });
        [[-0.95, -0.5], [0.95, -0.5], [-0.95, 0.5], [0.95, 0.5]].forEach(function (p2) {
            var leg = new THREE.Mesh(new THREE.BoxGeometry(0.15, 0.3, 0.15), blueDark);
            leg.position.set(p2[0], 0.15, p2[1]); g.add(leg);
        });
        var body = new THREE.Mesh(new THREE.BoxGeometry(2.2, 2.3, 1.3), blue);
        body.position.y = 1.35; g.add(body);
        var top = new THREE.Mesh(new THREE.BoxGeometry(2.26, 0.16, 1.36), blueDark);
        top.position.y = 2.55; g.add(top);
        for (var i = 0; i < 5; i++) {
            var slat = new THREE.Mesh(new THREE.BoxGeometry(1.5, 0.12, 0.06), blueDark);
            slat.position.set(0, 1.0 + i * 0.28, 0.68); g.add(slat);
        }
        var fan = new THREE.Mesh(new THREE.CylinderGeometry(0.55, 0.55, 0.12, 18), blueDark);
        fan.position.set(0, 2.66, 0); g.add(fan);
        var hub = new THREE.Mesh(new THREE.CylinderGeometry(0.12, 0.12, 0.16, 10), steel);
        hub.position.set(0, 2.72, 0); g.add(hub);
        var stub = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.18, 0.9, 12), steel);
        stub.rotation.z = Math.PI / 2;
        stub.position.set(1.5, 1.9, 0); g.add(stub);
        var cpanel = new THREE.Mesh(new THREE.BoxGeometry(0.5, 0.4, 0.08), dark);
        cpanel.position.set(-0.7, 1.9, 0.68); g.add(cpanel);
        var cscreen = new THREE.Mesh(new THREE.BoxGeometry(0.36, 0.24, 0.03), MAT.glass);
        cscreen.position.set(-0.7, 1.9, 0.73); g.add(cscreen);
    }, { w: 1.6, d: 0.8, h: 1.5 });

    // ISHIDA — мультиголовочный весовой дозатор: основание, конус,
    // два яруса дозаторов по кругу, центральная колонна
    reg('ishida', function (g) {
        var steel = MAT.steel, dark = MAT.dark;
        var base = new THREE.Mesh(new THREE.BoxGeometry(2.6, 1.5, 2.6), steel);
        base.position.y = 0.85; g.add(base);
        var plinth = new THREE.Mesh(new THREE.BoxGeometry(2.75, 0.18, 2.75), dark);
        plinth.position.y = 0.12; g.add(plinth);
        var badge = new THREE.Mesh(new THREE.BoxGeometry(1.1, 0.34, 0.04), MAT.white);
        badge.position.set(0, 0.95, 1.32); g.add(badge);
        [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(function (p) {
            var leg = new THREE.Mesh(new THREE.CylinderGeometry(0.09, 0.09, 0.75, 8), dark);
            leg.position.set(p[0], 1.95, p[1]); g.add(leg);
        });
        var cone = new THREE.Mesh(new THREE.CylinderGeometry(1.35, 0.5, 1.15, 22), steel);
        cone.position.y = 2.75; g.add(cone);
        var rim = new THREE.Mesh(new THREE.TorusGeometry(1.35, 0.06, 8, 24), dark);
        rim.position.y = 3.32; rim.rotation.x = Math.PI / 2; g.add(rim);
        var column = new THREE.Mesh(new THREE.CylinderGeometry(0.22, 0.22, 1.6, 12), dark);
        column.position.y = 4.0; g.add(column);
        for (var tier = 0; tier < 2; tier++) {
            var count = 12, rad = 1.75 - tier * 0.12, yy = 3.75 + tier * 0.62;
            for (var i = 0; i < count; i++) {
                var a = (i / count) * Math.PI * 2 + tier * 0.26;
                var head = new THREE.Mesh(new THREE.BoxGeometry(0.52, 0.5, 0.34), tier ? steel : dark);
                head.position.set(Math.cos(a) * rad, yy, Math.sin(a) * rad);
                head.lookAt(0, yy, 0);
                g.add(head);
                var flap = new THREE.Mesh(new THREE.BoxGeometry(0.46, 0.1, 0.3), dark);
                flap.position.set(Math.cos(a) * (rad + 0.24), yy - 0.28, Math.sin(a) * (rad + 0.24));
                flap.rotation.x = 0.5;
                g.add(flap);
            }
        }
        var topCap = new THREE.Mesh(new THREE.CylinderGeometry(0.55, 0.55, 0.22, 14), dark);
        topCap.position.y = 4.9; g.add(topCap);
    }, { w: 2.0, d: 2.0, h: 2.5 });

    // Транспортёр (transportband): лента с направляющими на ножках
    reg('conveyor', function (g) {
        var steel = MAT.steel, dark = MAT.dark;
        var frame = new THREE.Mesh(new THREE.BoxGeometry(5.7, 0.16, 1.25), steel);
        frame.position.y = 0.92; g.add(frame);
        var belt = new THREE.Mesh(new THREE.BoxGeometry(5.6, 0.12, 1.1), dark);
        belt.position.y = 1.05; g.add(belt);
        [-0.58, 0.58].forEach(function (zz) {
            var rail = new THREE.Mesh(new THREE.BoxGeometry(5.6, 0.22, 0.06), steel);
            rail.position.set(0, 1.22, zz); g.add(rail);
        });
        for (var i = -2; i <= 2; i++) {
            var leg = new THREE.Mesh(new THREE.BoxGeometry(0.12, 1.0, 0.12), dark);
            leg.position.set(i * 1.35, 0.5, -0.5); g.add(leg);
            var leg2 = leg.clone(); leg2.position.z = 0.5; g.add(leg2);
        }
        var roller1 = new THREE.Mesh(new THREE.CylinderGeometry(0.14, 0.14, 1.16, 12), steel);
        roller1.rotation.x = Math.PI / 2;
        roller1.position.set(-2.82, 1.05, 0); g.add(roller1);
        var roller2 = roller1.clone(); roller2.position.x = 2.82; g.add(roller2);
    }, { w: 3.0, d: 0.7, h: 0.8 });

    // draineertafel / drain table — нерж. стол для стекания: перфорированная
    // столешница с уклоном в жёлоб, бортик, каплесборник с выпуском, 4 опоры
    reg('drain_table', function (g) {
        var inox = MAT.inox, inoxDark = MAT.inoxDark, steel = MAT.steel;
        var W = 2.0, D = 0.9, TOP = 0.88;
        // подрамник
        box(g, W - 0.18, 0.07, D - 0.16, 0, TOP - 0.12, 0, inoxDark);
        [[-1, -1], [1, -1], [-1, 1], [1, 1]].forEach(function (p) {
            var lx = p[0] * (W / 2 - 0.14), lz = p[1] * (D / 2 - 0.12);
            cyl(g, 0.032, TOP - 0.18, lx, (TOP - 0.18) / 2, lz, steel);
            cyl(g, 0.055, 0.025, lx, 0.025, lz, MAT.rubber);
        });
        // поперечины
        box(g, W - 0.28, 0.05, 0.06, 0, 0.28, -D / 2 + 0.12, inoxDark);
        box(g, W - 0.28, 0.05, 0.06, 0, 0.28, D / 2 - 0.12, inoxDark);
        // каплесборник под столешницей (сток в +z), выпуск слева
        box(g, W - 0.1, 0.10, D - 0.12, 0, TOP - 0.22, 0.03, inox);
        cyl(g, 0.045, 0.16, -W / 2 + 0.18, TOP - 0.24, 0.22, inoxDark, 'x');
        // столешница: рама + настил из полос (щели = перфорация)
        box(g, W, 0.045, D, 0, TOP, 0, inox);
        var slatN = 11;
        for (var i = 0; i < slatN; i++) {
            var z = -D / 2 + 0.09 + i * ((D - 0.18) / (slatN - 1));
            var s = box(g, W - 0.16, 0.028, 0.055, 0, TOP + 0.032, z, MAT.white);
            s.rotation.x = -0.02;
        }
        // жёлоб-бортик по дальней кромке (сторона стока)
        box(g, W, 0.075, 0.05, 0, TOP + 0.055, D / 2 - 0.03, inox);
        box(g, W, 0.035, 0.035, 0, TOP + 0.10, D / 2 - 0.055, inoxDark);
        // боковые бортики
        box(g, 0.05, 0.07, D, -W / 2 + 0.03, TOP + 0.05, 0, inox);
        box(g, 0.05, 0.07, D, W / 2 - 0.03, TOP + 0.05, 0, inox);
        // задний брызгозащитный щиток
        box(g, W, 0.28, 0.035, 0, TOP + 0.22, -D / 2 + 0.025, inox);
        box(g, W, 0.028, 0.07, 0, TOP + 0.37, -D / 2 + 0.045, inoxDark);
    }, { w: 2.0, d: 0.9, h: 1.0 });

    // draaitafel / rotary accumulation table — круглый вращающийся стол
    // для линии Oktopus: нерж. диск, направляющие, станина с приводом
    reg('rotary_table', function (g) {
        var inox = MAT.inox, inoxDark = MAT.inoxDark, steel = MAT.steel, dark = MAT.dark;
        var R = 0.62, TOP = 0.85;
        // станина: конусная ножка + основание
        cyl(g, 0.20, TOP - 0.10, 0, (TOP - 0.10) / 2, 0, inoxDark);
        cyl(g, 0.32, 0.06, 0, 0.06, 0, dark);
        cyl(g, 0.24, 0.05, 0, 0.16, 0, inoxDark);
        // приводной кожух под диском
        cyl(g, 0.30, 0.16, 0, TOP - 0.28, 0, dark);
        cyl(g, 0.12, 0.10, 0, TOP - 0.28, 0, steel);
        // поворотный диск
        cyl(g, R, 0.05, 0, TOP, 0, inox);
        cyl(g, R - 0.03, 0.018, 0, TOP + 0.032, 0, MAT.white);
        // кольцевой бортик по краю диска
        // (несколько сегментов — визуально как гнутый поручень)
        for (var a = 0; a < 12; a++) {
            var ang = a * Math.PI / 6;
            var rx = Math.cos(ang) * (R - 0.01), rz = Math.sin(ang) * (R - 0.01);
            var seg = box(g, 0.30, 0.055, 0.035, rx, TOP + 0.075, rz, inox);
            seg.rotation.y = -ang + Math.PI / 2;
        }
        // вертикальные стойки поручня
        for (var b = 0; b < 6; b++) {
            var ang2 = b * Math.PI / 3 + 0.25;
            cyl(g, 0.016, 0.12, Math.cos(ang2) * (R - 0.01), TOP + 0.07, Math.sin(ang2) * (R - 0.01), inoxDark);
        }
        // поворотный поручень (верхнее кольцо)
        for (var c = 0; c < 12; c++) {
            var ang3 = c * Math.PI / 6 + 0.12;
            var rx3 = Math.cos(ang3) * (R - 0.01), rz3 = Math.sin(ang3) * (R - 0.01);
            var seg3 = box(g, 0.30, 0.03, 0.03, rx3, TOP + 0.135, rz3, inox);
            seg3.rotation.y = -ang3 + Math.PI / 2;
        }
        // регулируемая направляющая «лопатка» (распределитель продукта)
        var fin = box(g, 0.34, 0.10, 0.028, 0.16, TOP + 0.12, -0.18, MAT.white);
        fin.rotation.y = 0.7;
        cyl(g, 0.018, 0.16, 0.02, TOP + 0.12, -0.02, inoxDark);
        // пульт с кнопкой стоп
        box(g, 0.22, 0.30, 0.16, 0.42, TOP + 0.18, -0.38, dark);
        cyl(g, 0.035, 0.03, 0.42, TOP + 0.30, -0.47, MAT.green);
        // кабельный ввод
        cyl(g, 0.03, 0.12, -0.22, 0.10, 0.18, MAT.rubber, 'x');
    }, { w: 1.3, d: 1.3, h: 1.0 });

    // CAVECO Ypsilon — вакуумный клиппер: нерж. корпус на колёсах,
    // подающая лента слева, синий кожух клиппера, пульт с экраном справа
    reg('ypsilon', function (g) {
        var steel = MAT.steel, dark = MAT.dark;
        var inox = MAT.inox, inoxDark = MAT.inoxDark;
        var blueGlass = MAT.glassBlue, rubber = MAT.rubber;
        var yellow = MAT.yellow, redBtn = MAT.red;
        // корпус
        var body = new THREE.Mesh(new THREE.BoxGeometry(3.4, 1.9, 1.9), inox);
        body.position.set(0, 1.25, 0); g.add(body);
        var base = new THREE.Mesh(new THREE.BoxGeometry(3.5, 0.16, 2.0), inoxDark);
        base.position.y = 0.32; g.add(base);
        // колёса
        [[-1.45, -0.72], [1.45, -0.72], [-1.45, 0.72], [1.45, 0.72]].forEach(function (w) {
            var wheel = new THREE.Mesh(new THREE.CylinderGeometry(0.17, 0.17, 0.12, 12), rubber);
            wheel.rotation.z = Math.PI / 2;
            wheel.position.set(w[0], 0.17, w[1]); g.add(wheel);
        });
        // подающая лента слева
        var inBelt = new THREE.Mesh(new THREE.BoxGeometry(3.6, 0.12, 1.1), rubber);
        inBelt.position.set(-4.4, 1.06, 0); g.add(inBelt);
        var inFrame = new THREE.Mesh(new THREE.BoxGeometry(3.7, 0.14, 1.2), inoxDark);
        inFrame.position.set(-4.4, 0.94, 0); g.add(inFrame);
        [-0.5, 0.5].forEach(function (zz) {
            var rail = new THREE.Mesh(new THREE.BoxGeometry(3.6, 0.18, 0.06), inox);
            rail.position.set(-4.4, 1.22, zz); g.add(rail);
        });
        for (var i = 0; i < 3; i++) {
            var leg = new THREE.Mesh(new THREE.BoxGeometry(0.1, 1.0, 0.1), inoxDark);
            leg.position.set(-5.7 + i * 1.35, 0.5, -0.5); g.add(leg);
            var leg2 = leg.clone(); leg2.position.z = 0.5; g.add(leg2);
        }
        // синий прозрачный кожух клиппера (центр-право)
        var hood = new THREE.Mesh(new THREE.BoxGeometry(1.7, 1.25, 1.75), blueGlass);
        hood.position.set(0.55, 2.6, 0); g.add(hood);
        var hoodTop = new THREE.Mesh(new THREE.BoxGeometry(1.78, 0.1, 1.83), inoxDark);
        hoodTop.position.set(0.55, 3.26, 0); g.add(hoodTop);
        // клиппер-голова внутри кожуха
        var clipHead = new THREE.Mesh(new THREE.CylinderGeometry(0.32, 0.32, 1.0, 14), steel);
        clipHead.position.set(0.55, 2.6, 0); g.add(clipHead);
        // пульт с экраном и аварийной кнопкой (справа сверху)
        var panel = new THREE.Mesh(new THREE.BoxGeometry(1.35, 1.15, 1.35), inox);
        panel.position.set(3.0, 3.05, 0); g.add(panel);
        var panelBase = new THREE.Mesh(new THREE.BoxGeometry(1.2, 1.1, 1.2), inoxDark);
        panelBase.position.set(3.0, 1.95, 0); g.add(panelBase);
        var screen = new THREE.Mesh(new THREE.BoxGeometry(0.95, 0.55, 0.05), dark);
        screen.position.set(3.0, 3.15, 0.7); g.add(screen);
        var screenGlow = new THREE.Mesh(new THREE.BoxGeometry(0.8, 0.42, 0.02), MAT.glass);
        screenGlow.position.set(3.0, 3.15, 0.73); g.add(screenGlow);
        var estop = new THREE.Mesh(new THREE.CylinderGeometry(0.14, 0.14, 0.12, 12), yellow);
        estop.rotation.x = Math.PI / 2;
        estop.position.set(3.45, 2.75, 0.72); g.add(estop);
        var estopBtn = new THREE.Mesh(new THREE.CylinderGeometry(0.1, 0.1, 0.1, 12), redBtn);
        estopBtn.rotation.x = Math.PI / 2;
        estopBtn.position.set(3.45, 2.75, 0.8); g.add(estopBtn);
        // выпускная лента справа
        var outBelt = new THREE.Mesh(new THREE.BoxGeometry(2.2, 0.12, 1.1), rubber);
        outBelt.position.set(5.0, 1.06, 0); g.add(outBelt);
        var outFrame = new THREE.Mesh(new THREE.BoxGeometry(2.3, 0.14, 1.2), inoxDark);
        outFrame.position.set(5.0, 0.94, 0); g.add(outFrame);
        [-0.5, 0.5].forEach(function (zz) {
            var rail = new THREE.Mesh(new THREE.BoxGeometry(2.2, 0.18, 0.06), inox);
            rail.position.set(5.0, 1.22, zz); g.add(rail);
        });
        var outLeg1 = new THREE.Mesh(new THREE.BoxGeometry(0.1, 1.0, 0.1), inoxDark);
        outLeg1.position.set(5.6, 0.5, -0.5); g.add(outLeg1);
        var outLeg2 = outLeg1.clone(); outLeg2.position.z = 0.5; g.add(outLeg2);
    }, { w: 6.2, d: 1.1, h: 1.8 });

    // Наклонный ленточный транспортёр: синяя лента с перегородками,
    // мотор сверху, пульт с аварийной кнопкой, рама на колёсах
    reg('incline', function (g) {
        var dark = MAT.dark;
        var steelW = MAT.pale;
        var steelD = mk(0xb8c0c8, { metalness: 0.55, roughness: 0.45 });
        var beltBlue = MAT.blueBelt;
        var cleatTeal = mk(0x1d9c8c, { metalness: 0.1, roughness: 0.6 });
        var yellowBtn = MAT.yellow, redBtn2 = MAT.red;
        var ANG = Math.PI / 6.2;
        var LEN = 6.2;
        var belt = new THREE.Mesh(new THREE.BoxGeometry(LEN, 0.1, 1.25), beltBlue);
        belt.rotation.z = ANG;
        belt.position.set(0, 2.2, 0); g.add(belt);
        for (var i = -2; i <= 2; i++) {
            var cleat = new THREE.Mesh(new THREE.BoxGeometry(0.1, 0.28, 1.25), cleatTeal);
            var t = i * 1.15;
            cleat.position.set(t * Math.cos(ANG), 2.2 + t * Math.sin(ANG) + 0.18, 0);
            cleat.rotation.z = ANG; g.add(cleat);
        }
        [-0.72, 0.72].forEach(function (zz) {
            var rail = new THREE.Mesh(new THREE.BoxGeometry(LEN, 0.22, 0.07), steelW);
            rail.rotation.z = ANG;
            rail.position.set(0, 2.32, zz); g.add(rail);
        });
        var base = new THREE.Mesh(new THREE.BoxGeometry(3.0, 0.14, 1.7), steelD);
        base.position.set(-1.6, 0.85, 0); g.add(base);
        var upright = new THREE.Mesh(new THREE.BoxGeometry(0.18, 2.2, 0.18), steelD);
        upright.position.set(-1.6, 1.85, -0.7); g.add(upright);
        var upright2 = upright.clone(); upright2.position.z = 0.7; g.add(upright2);
        [[-2.7, -0.65], [-2.7, 0.65], [-0.5, -0.65], [-0.5, 0.65]].forEach(function (w) {
            var wheel = new THREE.Mesh(new THREE.CylinderGeometry(0.22, 0.22, 0.12, 12), steelD);
            wheel.rotation.z = Math.PI / 2;
            wheel.position.set(w[0], 0.22, w[1]); g.add(wheel);
        });
        var motor = new THREE.Mesh(new THREE.CylinderGeometry(0.32, 0.32, 1.1, 14), steelW);
        motor.rotation.x = Math.PI / 2;
        motor.position.set(2.55, 3.95, -0.85); g.add(motor);
        var gearbox = new THREE.Mesh(new THREE.BoxGeometry(0.75, 0.75, 0.7), steelD);
        gearbox.position.set(2.55, 3.95, -0.15); g.add(gearbox);
        var drum = new THREE.Mesh(new THREE.CylinderGeometry(0.3, 0.3, 1.35, 14), steelD);
        drum.rotation.x = Math.PI / 2;
        drum.position.set(3.05, 3.95, 0); g.add(drum);
        var panel = new THREE.Mesh(new THREE.BoxGeometry(0.55, 0.7, 0.28), steelW);
        panel.position.set(1.6, 3.35, -0.85); g.add(panel);
        var screen = new THREE.Mesh(new THREE.BoxGeometry(0.38, 0.22, 0.03), dark);
        screen.position.set(1.6, 3.55, -0.71); g.add(screen);
        var ebtn = new THREE.Mesh(new THREE.CylinderGeometry(0.11, 0.11, 0.1, 12), redBtn2);
        ebtn.rotation.x = Math.PI / 2;
        ebtn.position.set(1.6, 3.15, -0.68); g.add(ebtn);
        var ebase = new THREE.Mesh(new THREE.CylinderGeometry(0.15, 0.15, 0.06, 12), yellowBtn);
        ebase.rotation.x = Math.PI / 2;
        ebase.position.set(1.6, 3.15, -0.72); g.add(ebase);
        var hop = new THREE.Mesh(new THREE.BoxGeometry(1.5, 0.9, 1.5), steelW);
        hop.position.set(-3.4, 1.0, 0); g.add(hop);
        var hopperT = new THREE.Mesh(new THREE.BoxGeometry(1.7, 0.1, 1.7), steelD);
        hopperT.position.set(-3.4, 1.5, 0); g.add(hopperT);
    }, { w: 4.2, d: 0.9, h: 2.1 });

    // ---- style resolution + air demand ------------------------------------
    // Researched per-model figures (docs/СПРАВОЧНИК_ПОТРЕБЛЕНИЯ_СТАНКОВ.md).
    // Only the consumers are listed; everything else is 0.
    // NOTE: `norm()` collapses punctuation to single spaces, so patterns must
    // match normalised text ("CAVECO - 2" -> "caveco 2").
    var AIR = [
        [/(caveco [2345]|caveco skin|skin machine|^ypsilon|ypsilon$)/, 45],
        [/(magic|caveco 1)/, 30],
        [/(penta)/, 18],
        [/(meat slicer|nock|mbc)/, 6],
        [/(ishida|weger)/, 6],
        [/(verbufa|spie)/, 4],
        [/(oktopus|octopus)/, 3.6],
        [/(pro ?seal)/, 3],
        [/(vulbus|hp30|vemag hp)/, 2.4],
        [/(klips)/, 2.4],
        [/(loma|metaaldetector|md304|q4w45|iq4)/, 2.5],
        [/(guilloit|guillot)/, 2],
        [/(bandall|bander)/, 0.9],
        [/(snelport|dynaco)/, 0.6],
        [/(vs227|worstmachine)/, 0.5],
        [/(fm250|hamburger vorm)/, 0.5]
    ];

    function norm(s) {
        return (s || '').toString().toLowerCase()
            .replace(/u0308/g, '')
            .replace(/[üûù]/g, 'u')
            .replace(/[éèêë]/g, 'e')
            .replace(/[äâà]/g, 'a')
            .replace(/[öô]/g, 'o')
            .replace(/[ïî]/g, 'i')
            .replace(/[^a-z0-9]+/g, ' ')
            .trim();
    }

    function airDemand(m) {
        m = m || {};
        var hay = norm([m.name, m.manufacturer, m.machine_type || m.type, m.model].join(' '));
        for (var i = 0; i < AIR.length; i++) {
            if (AIR[i][0].test(hay)) return AIR[i][1];
        }
        return 0;
    }

    // order matters: most specific patterns first
    var RULES = [
        [/(drain|draineer|drainage ?tafel|lektafel|aflekker|droogtafel|drain ?table)/, 'drain_table'],
        [/(draaitafel|draai ?tafel|draainde|rotary ?table|turntable|draaiplateau|carrousel)/, 'rotary_table'],
        [/(lift)/, 'lift'],                                  // 'Lift Gunter' before gunther/tumbler
        [/(gt1|tray seal|proseal|pro seal)/, 'trayseal'],
        [/(bandall|bander|banding|bundel)/, 'bander'],
        [/(penta ?vac|penta 2100|vffs|ulma|vertic|bagger)/, 'vffs'],
        [/(trommel|tumbler|gunther|ghunter|gunter trommel)/, 'tumbler'],
        [/(menger|mpr |rühle|rhule|ruhle|mixer|marinat)/, 'mixer'],
        [/(cretel|henkel|henkelman|polar|vacuum|vacuummachine|vacuum machine|vacu m|dubbelkamer|double chamber)/, 'vacuum'],
        [/(oktopus|octopus|label|etiket|vws)/, 'labeler'],
        [/(metaaldetector|metal detect|md304|iq4|iq3|q4w45|loma)/, 'detector'],
        [/(icombi|combi ?pro|rational|combi steamer)/, 'oven'],
        [/(vriestun|freezer|iqf|ces |ces-|vries)/, 'freezer'],
        [/(snelport|dynaco|d 313|roldeur|high speed door|sectional)/, 'door'],
        [/(verbufa|vsp|inject|pekel|brine|spi[eë])/, 'injector'],
        [/(tm 203|guilloit|guillot|cutoff|cut off|cutting machine|snijblok)/, 'cutoff'],
        [/(vs227|worstmachine|sausage|rookworst|linker)/, 'sausage'],
        [/(fm250|gehaakt|mmp 220|hamburger|former|portie)/, 'former'],
        [/(klips|clipper|poly clip|clip)/, 'clipper'],
        [/(treif|argon|cube cut|dicer|blokjes)/, 'dicer'],
        [/(mhs|pce70|pce 70|slicer|portion cut|nock|mbc|meat slicer|vlees snij)/, 'slicer'],
        [/(steen|st 700|band ?saw|zaag|bandschijf)/, 'saw'],
        [/(boldt|vlees molen|molen|grinder|mincer)/, 'grinder'],
        [/(bakken|stoomoven|steam oven|oven [0-9]|oven$)/, 'ovenbak'],
        [/(vulbus|hp30|hp 30|filler|vulmachine|worst snij|worstsnij)/, 'filler'],
        [/(ypsilon|caveco|magic|skin machine|vacuum skin|inpak)/, 'ypsilon'],
        [/(ishida|weger|multihead|weeg)/, 'ishida'],
        [/(conveyor|transportband|band |incline|opvoer|elevator|bucket)/, 'conveyor'],
        [/(compressor|schroefcompressor)/, 'compressor']
    ];

    // Brands are resolved from the NAME alone first: CRM «type» fields are
    // user-entered and often describe an accessory instead of the machine
    // (ISHIDA carries the type «Lift, vlees verdelen»).
    var BRAND = [
        [/(drain|draineer|lektafel|aflekker)/, 'drain_table'],
        [/(draaitafel|draai ?tafel|draainde|rotary|turntable|draaiplateau|carrousel)/, 'rotary_table'],
        [/(lift)/, 'lift'],
        [/(ishida|weger)/, 'ishida'],
        [/(treif|argon)/, 'dicer'],
        [/(caveco|ypsilon|magic|skin machine)/, 'ypsilon'],
        [/(vulbus|vemag hp|hp30)/, 'filler'],
        [/(rational|icombi)/, 'oven'],
        [/(loma|metaaldetector|md304|q4w45)/, 'detector'],
        [/(mhs|nock|mbc|slicer|portion cut)/, 'slicer'],
        [/(boldt)/, 'grinder'],
        [/(steen|st 700)/, 'saw'],
        [/(oktopus|octopus)/, 'labeler'],
        [/(pro ?seal)/, 'trayseal'],
        [/(penta)/, 'vffs'],
        [/(bandall)/, 'bander'],
        [/(henkelman|cretel)/, 'vacuum'],
        [/(ghunter|gunther|trommel|tumbler)/, 'tumbler'],
        [/(rhule|ruhle|rühle|menger)/, 'mixer'],
        [/(verbufa|spi[eë])/, 'injector'],
        [/(dynaco|snelport)/, 'door'],
        [/(klips)/, 'clipper'],
        [/(guilloit|guillot)/, 'cutoff'],
        [/(gehaakt|mmp|hamburger|fm250)/, 'former'],
        [/(worstmachine|vs227)/, 'sausage'],
        [/(vriestun|ces|freezer|iqf)/, 'freezer'],
        [/(bakken|stoomoven)/, 'ovenbak']
    ];

    function styleFor(m) {
        m = m || {};
        var nm = norm(m.name), i;
        for (i = 0; i < BRAND.length; i++) {
            if (BRAND[i][0].test(nm)) return BRAND[i][1];
        }
        // затем точные поля (имя / производитель / тип / модель),
        // свободное описание — только последним проходом: оно часто содержит
        // лишние слова («Vlees molen») и даёт ложные совпадения
        var core = norm([m.name, m.manufacturer, m.machine_type || m.type, m.model].join(' '));
        for (i = 0; i < RULES.length; i++) {
            if (RULES[i][0].test(core)) return RULES[i][1];
        }
        var loose = norm([core, m.description].join(' '));
        for (i = 0; i < RULES.length; i++) {
            if (RULES[i][0].test(loose)) return RULES[i][1];
        }
        return 'cabinet';
    }

    function footprint(id) {
        var b = BUILDERS[id];
        return (b && b.fp) || { w: 1.4, d: 1.2, h: 1.6 };
    }

    function build(d) {
        var b = BUILDERS[d.style];
        if (!b) return null;
        var g = new THREE.Group();
        if (d.variant) g.userData.variant = d.variant;
        b.fn(g, d);
        return g;
    }

    global.MachineModels = {
        build: build,
        styleFor: styleFor,
        airDemand: airDemand,
        footprint: footprint,
        styles: function () { return Object.keys(BUILDERS); },
        materials: MAT
    };
})(window);
