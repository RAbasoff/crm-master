/* utility_networks.js — water + electricity distribution on the 3D factory map.
 *
 * Same convention as air_network.js: backbone first, per-machine drops recompute
 * automatically as machines move. Geometry is generated from the building ring
 * (shared with the air network) so all three utilities read alike.
 *
 * Exposes: window.UtilityNets = {
 *   rebuild(THREE, machines) -> { water: THREE.Group, power: THREE.Group },
 *   waterDemand(m), powerDemand(m)
 * }
 */
(function (global) {
    'use strict';

    // Heights (m) — stacked so the three utilities don't hide each other:
    //   air  4.50  (air_network.js)
    //   power 4.10 cable tray
    //   water 3.40 main
    var W_MAIN_H = 3.40, W_DROP_H = 1.00;
    var P_MAIN_H = 4.10, P_DROP_H = 0.40;

    // Radii exaggerated ~3× (real DN is sub-pixel at 76 × 60 m).
    var W_R_MAIN = 0.085, W_R_DROP = 0.036;
    var P_R_TRAY = 0.055, P_R_CABLE = 0.028;

    var COL_W_MAIN = 0x1565c0, COL_W_DROP = 0x42a5f5;
    var COL_P_TRAY = 0xf9a825, COL_P_CABLE = 0xff8f00, COL_P_CAB = 0x616161;

    // Building perimeter ring (same as air_network.json ring).
    var RING = [[-35.55, -27.3], [35.55, -27.3], [35.55, 27.3], [-35.55, 27.3], [-35.55, -27.3]];

    // Electrical cabinets along the walls (x, z) — feeder points for the tray.
    var CABINETS = [
        [-33.5, -20.0], [-33.5, -8.0], [-33.5, 4.0], [-33.5, 16.0],
        [33.5, -16.0], [33.5, 0.0], [33.5, 14.0],
        [-8.0, 25.5], [12.0, -25.5]
    ];

    // Water service manifolds along the walls (x, z).
    var WATER_MANIFOLDS = [
        [-33.5, -18.0], [-33.5, 2.0], [-33.5, 18.0],
        [33.5, -12.0], [33.5, 10.0],
        [0.0, 25.5], [8.0, -25.5]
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

    // Water demand in l/min (process / steam / wash-down). 0 = no drop.
    // Anchored on docs/СПРАВОЧНИК_ПОТРЕБЛЕНИЯ_СТАНКОВ.md + class typicals.
    var WATER = [
        [/(rational|icombi|combi ?pro)/, 1.5],
        [/(verbufa|spie|inject|pekel|brine)/, 0.8],
        [/(bakken|stoomoven|steam oven|handtmann|rookoven)/, 2.0],
        [/(vriestun|freezer|iqf|ces )/, 1.2],
        [/(trommel|tumbler|gunther|ghunter|menger|mpr |rühle|rhule|ruhle|mixer)/, 1.0],
        [/(vulbus|hp30|vemag hp|filler)/, 0.5],
        [/(boldt|vlees molen|molen|grinder|mincer)/, 0.5],
        [/(guilloit|guillot|cutoff|tm 203)/, 0.3],
        [/(pro ?seal|tray seal)/, 0.3],
        [/(vacuum|cretel|henkelman|polar|vacu m|dubbelkamer)/, 0.2]
    ];

    // Power demand in kW (for cable visual weight). Every machine gets a drop.
    var POWER = [
        [/(vulbus|hp30|vemag hp)/, 34],
        [/(vriestun|freezer|iqf|ces )/, 19],
        [/(rational 10|icombi 10)/, 18.7],
        [/(rational 6|icombi 6|rational|icombi|combi ?pro)/, 10.8],
        [/(boldt|vlees molen|molen|grinder|mincer)/, 10],
        [/(pro ?seal|tray seal)/, 10],
        [/(ypsilon|caveco|magic|skin machine)/, 8],
        [/(ghunter|gunther|trommel|tumbler)/, 6.5],
        [/(penta)/, 4.5],
        [/(cretel|henkelman|polar|vacuum|vacu m)/, 3.5],
        [/(mhs|pce70|slicer|portion cut)/, 3.5],
        [/(treif|argon|dicer|blokjes)/, 3],
        [/(verbufa|spie|inject|pekel)/, 3],
        [/(rhule|ruhle|rühle|menger|mpr )/, 3],
        [/(tm 203|guilloit|guillot|cutoff)/, 3],
        [/(steen|st 700|band ?saw|zaag)/, 3],
        [/(gehaakt|mmp 220|hamburger|fm250|former)/, 2.5],
        [/(klips|clipper|poly clip)/, 2],
        [/(ishida|weger|multihead|weeg)/, 2],
        [/(vs227|worstmachine|sausage)/, 3],
        [/(loma|metaaldetector|md304|q4w45|iq4)/, 0.7],
        [/(oktopus|octopus|label|etiket|vws)/, 1],
        [/(bandall|bander|banding)/, 0.5],
        [/(lift)/, 2.5],
        [/(snelport|dynaco|roldeur|high speed door)/, 1.1],
        [/(meat slicer|nock|mbc)/, 1.9],
        [/(oven|bakken|stoomoven)/, 6]
    ];

    function match(table, m) {
        m = m || {};
        var hay = norm([m.name, m.manufacturer, m.machine_type || m.type, m.model].join(' '));
        for (var i = 0; i < table.length; i++) {
            if (table[i][0].test(hay)) return table[i][1];
        }
        return 0;
    }

    function waterDemand(m) { return match(WATER, m); }
    function powerDemand(m) {
        var kw = match(POWER, m);
        return kw || 1.0; // every machine needs power
    }

    function tube(THREE, g, pts, r, color) {
        if (!pts || pts.length < 2) return;
        var mat = new THREE.MeshStandardMaterial({
            color: color, metalness: 0.55, roughness: 0.35
        });
        for (var i = 0; i < pts.length - 1; i++) {
            var a = new THREE.Vector3(pts[i][0], pts[i][1], pts[i][2]);
            var b = new THREE.Vector3(pts[i + 1][0], pts[i + 1][1], pts[i + 1][2]);
            var dir = b.clone().sub(a), L = dir.length();
            if (L < 0.02) continue;
            var m = new THREE.Mesh(new THREE.CylinderGeometry(r, r, L, 10), mat);
            m.position.copy(a).add(b).multiplyScalar(0.5);
            m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.normalize());
            g.add(m);
        }
        pts.forEach(function (p) {
            var s = new THREE.Mesh(new THREE.SphereGeometry(r * 1.5, 8, 6), mat);
            s.position.set(p[0], p[1], p[2]);
            g.add(s);
        });
    }

    function box(THREE, g, w, h, d, x, y, z, color, opacity) {
        var mat = new THREE.MeshStandardMaterial({
            color: color, transparent: opacity != null, opacity: opacity == null ? 1 : opacity,
            roughness: 0.6, metalness: 0.2
        });
        var m = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), mat);
        m.position.set(x, y, z);
        g.add(m);
        return m;
    }

    function nearestOnPoly(x, z, poly) {
        var best = null, bestD = Infinity;
        for (var i = 0; i < poly.length - 1; i++) {
            var ax = poly[i][0], az = poly[i][1];
            var bx = poly[i + 1][0], bz = poly[i + 1][1];
            var dx = bx - ax, dz = bz - az;
            var L2 = dx * dx + dz * dz;
            var t = L2 > 0 ? ((x - ax) * dx + (z - az) * dz) / L2 : 0;
            t = Math.max(0, Math.min(1, t));
            var qx = ax + dx * t, qz = az + dz * t;
            var dist = (x - qx) * (x - qx) + (z - qz) * (z - qz);
            if (dist < bestD) { bestD = dist; best = [qx, qz]; }
        }
        return best || [x, z];
    }

    function nearestOf(x, z, pts) {
        var best = pts[0], bestD = Infinity;
        for (var i = 0; i < pts.length; i++) {
            var dx = pts[i][0] - x, dz = pts[i][1] - z;
            var d = dx * dx + dz * dz;
            if (d < bestD) { bestD = d; best = pts[i]; }
        }
        return best;
    }

    /** orthogonal route: source point -> (m.x, source.z) -> machine -> drop */
    function routeTo(sx, sz, mx, mz, mainH, dropH) {
        var pts = [[sx, mainH, sz]];
        if (Math.abs(sz - mz) > 0.4) pts.push([sx, mainH, mz]);
        if (Math.abs(sx - mx) > 0.4) pts.push([mx, mainH, mz]);
        pts.push([mx, dropH, mz]);
        return pts;
    }

    function buildWater(THREE, machines) {
        var g = new THREE.Group();
        // main ring
        tube(THREE, g, RING.map(function (p) { return [p[0], W_MAIN_H, p[1]]; }),
             W_R_MAIN, COL_W_MAIN);
        // manifolds (small boxes on the ring)
        WATER_MANIFOLDS.forEach(function (p) {
            box(THREE, g, 0.7, 0.5, 0.7, p[0], W_MAIN_H - 0.15, p[1], COL_W_MAIN, 0.85);
        });
        // drops
        (machines || []).forEach(function (m) {
            if (m.off) return;
            var lmin = waterDemand(m);
            if (!lmin) return;
            var mx = m.x || 0, mz = m.z || 0;
            var src = nearestOf(mx, mz, WATER_MANIFOLDS);
            // if manifold is far, tap the ring instead
            var dMan = (src[0] - mx) * (src[0] - mx) + (src[1] - mz) * (src[1] - mz);
            if (dMan > 20 * 20) {
                var rp = nearestOnPoly(mx, mz, RING);
                tube(THREE, g, routeTo(rp[0], rp[1], mx, mz, W_MAIN_H, W_DROP_H),
                     lmin >= 1.5 ? W_R_MAIN * 0.7 : W_R_DROP, COL_W_DROP);
            } else {
                tube(THREE, g, routeTo(src[0], src[1], mx, mz, W_MAIN_H, W_DROP_H),
                     lmin >= 1.5 ? W_R_MAIN * 0.7 : W_R_DROP, COL_W_DROP);
            }
        });
        return g;
    }

    function buildPower(THREE, machines) {
        var g = new THREE.Group();
        // cable tray ring
        tube(THREE, g, RING.map(function (p) { return [p[0], P_MAIN_H, p[1]]; }),
             P_R_TRAY, COL_P_TRAY);
        // cabinet blocks
        CABINETS.forEach(function (p) {
            box(THREE, g, 1.0, 1.8, 0.5, p[0], 0.9, p[1], COL_P_CAB, 0.9);
            // feeder up to the tray
            tube(THREE, g, [[p[0], 1.8, p[1]], [p[0], P_MAIN_H, p[1]]], P_R_CABLE, COL_P_CABLE);
        });
        // drops to every machine
        (machines || []).forEach(function (m) {
            if (m.off) return;
            var mx = m.x || 0, mz = m.z || 0;
            var cab = nearestOf(mx, mz, CABINETS);
            var kw = powerDemand(m);
            var r = kw >= 10 ? P_R_CABLE * 1.4 : P_R_CABLE;
            tube(THREE, g, routeTo(cab[0], cab[1], mx, mz, P_MAIN_H, P_DROP_H), r, COL_P_CABLE);
        });
        return g;
    }

    function rebuild(THREE, machines) {
        return {
            water: buildWater(THREE, machines),
            power: buildPower(THREE, machines)
        };
    }

    global.UtilityNets = {
        rebuild: rebuild,
        waterDemand: waterDemand,
        powerDemand: powerDemand,
        RING: RING,
        CABINETS: CABINETS,
        WATER_MANIFOLDS: WATER_MANIFOLDS
    };
})(window);
