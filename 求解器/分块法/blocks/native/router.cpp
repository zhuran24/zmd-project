// Joint placement and routing of rectangles on a bounded grid. All sizes,
// source locations, material nets and output counts come from the problem state.
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdlib>
#ifdef __linux__
#include <csignal>
#include <sys/prctl.h>
#include <unistd.h>
#endif
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <numeric>
#include <queue>
#include <random>
#include <stdexcept>
#include <string>
#include <vector>
using namespace std;
using Clock = chrono::steady_clock;
mt19937 rng;
int ri(int n) {
    return int(rng() % n);
}
double rnd() {
    return (rng() + .5) / (double(rng.max()) + 1);
}

// BodyType is the on-disk code in protocol.py. Code 4 is retired.
enum class BodyType : int {
    Wall = 0,
    Facility = 1,
    Pole = 2,
    SparePole = 3,
    Obstacle = 5,
    Core = 6,
    CorePort = 7,
    Splitter = 8,
    Merger = 9,
    InPin = 10,
    OutPin = 11,
};

enum class DirectMode { None, OutOnly, Both };
DirectMode directMode = DirectMode::Both;
bool allowBoundaryBridge = true;
bool ignorePower = false;
bool softRoutes = false;
bool intensive = false;
double conflictWeight = 25;

int stride, xmax, low, high, gridSize, dx[4], xstep[4] = {0, 1, 0, -1}, ystep[4] = {-1, 0, 1, 0};
int at(int x, int y) {
    return (y - low + 1) * stride + x + 1;
}
int xx(int c) {
    return c % stride - 1;
}
int yy(int c) {
    return c / stride - 1 + low;
}
int dir(int c, int e) {
    int a = e - c;
    return a == -stride ? 0 : a == 1 ? 1 : a == stride ? 2 : 3;
}
struct Body {
    BodyType type;
    int x, y, bw, bh, d;
    bool virtualPin() const { return type == BodyType::InPin || type == BodyType::OutPin; }
    bool junction() const { return type == BodyType::Splitter || type == BodyType::Merger; }
    bool movable() const {
        return type == BodyType::Facility || type == BodyType::Pole || junction();
    }
    bool occupiesLand() const { return type != BodyType::SparePole && !virtualPin(); }

    int w() const { return d % 2 ? bh : bw; }
    int h() const { return d % 2 ? bw : bh; }
    int x2() const { return x + w() - 1; }
    int y2() const { return y + h() - 1; }
};
struct Net {
    int a, b, mat;
    vector<int> path;
};
struct State {
    vector<Body> body;
    vector<Net> nets;
    vector<int> depths, unpowered, missing, congested;
    int rowDepthSum = 0, length = 0, crosses = 0, poles = 0, conflicts = 0;
    int defects() const { return int(unpowered.size() + missing.size()) + conflicts; }
    double score = 0;
};
bool overlaps(const Body& a, const Body& b) {
    return !a.virtualPin() && !b.virtualPin() && a.x <= b.x2() && b.x <= a.x2() && a.y <= b.y2() &&
           b.y <= a.y2();
}
bool hits(int c, const Body& u) {
    return xx(c) >= u.x && xx(c) <= u.x2() && yy(c) >= u.y && yy(c) <= u.y2();
}
bool supplies(const Body& p, const Body& u) {
    return p.x - 5 <= u.x2() && u.x <= p.x2() + 5 && p.y - 5 <= u.y2() && u.y <= p.y2() + 5;
}

State readState(const string& path) {
    ifstream input(path);
    int bodies, nets;
    if (!(input >> xmax >> low >> high >> bodies >> nets)) throw runtime_error("state header");
    stride = xmax + 3;
    gridSize = (high - low + 2) * stride;
    dx[0] = -stride;
    dx[1] = 1;
    dx[2] = stride;
    dx[3] = -1;

    State state;
    for (int i = 0; i < bodies; ++i) {
        int code;
        Body b;
        if (!(input >> code >> b.x >> b.y >> b.bw >> b.bh >> b.d))
            throw runtime_error("body record");
        b.type = static_cast<BodyType>(code);
        state.body.push_back(b);
    }
    for (int i = 0; i < nets; ++i) {
        Net net;
        int length;
        if (!(input >> net.a >> net.b >> net.mat >> length) || net.a < 0 || net.a >= bodies ||
            net.b < 0 || net.b >= bodies || length < 0)
            throw runtime_error("net record");
        for (int j = 0; j < length; ++j) {
            int x, y;
            if (!(input >> x >> y)) throw runtime_error("route record");
            net.path.push_back(at(x, y));
        }
        state.nets.push_back(move(net));
    }
    return state;
}

void save(const State& s, string path) {
    ofstream f(path + ".new");
    f << xmax << " " << low << " " << high << " " << s.body.size() << " " << s.nets.size() << "\n";
    for (auto& b : s.body)
        f << static_cast<int>(b.type) << " " << b.x << " " << b.y << " " << b.bw << " " << b.bh
          << " " << b.d << "\n";
    for (auto& n : s.nets) {
        f << n.a << " " << n.b << " " << n.mat << " " << n.path.size();
        for (int c : n.path) f << " " << xx(c) << " " << yy(c);
        f << "\n";
    }
    f.close();
    filesystem::rename(path + ".new", path);
}
struct Grid {
    vector<int> mask; // -1 = solid; other values are used belt sides (N/E/S/W bits).
    vector<unsigned char> portUsed;
    Grid(const State& s) : mask(gridSize, -1), portUsed(gridSize * 4, 0) {
        for (int y = low; y < high; y++)
            fill(mask.begin() + at(0, y), mask.begin() + at(xmax, y), 0);
        for (auto& b : s.body)
            if (b.occupiesLand())
                for (int y = b.y; y <= b.y2(); y++)
                    for (int x = b.x; x <= b.x2(); x++) mask[at(x, y)] = -1;
    }
    bool hasPort(int c, int d) const { return portUsed[c * 4 + d] != 0; }
    void add(const vector<int>& p) {
        if (p.size() >= 2) {
            portUsed[p.front() * 4 + dir(p.front(), p[1])] = 1;
            int m = int(p.size());
            portUsed[p[m - 1] * 4 + dir(p[m - 1], p[m - 2])] = 1;
        }
        for (int i = 1; i + 1 < (int)p.size(); i++)
            mask[p[i]] |= 1 << dir(p[i], p[i - 1]) | 1 << dir(p[i], p[i + 1]);
    }
};
struct Weights {
    double length = .16, cross = .10, power = 55, miss = 64, poles = .40;
};
Weights weights;
vector<int> ports(const Body& u, bool output);
// d is the direction of flow, including at a receiving mouth.
bool acceptsDirection(const Body& b, int d, bool out) {
    if ((b.type == BodyType::Splitter && out) || (b.type == BodyType::Merger && !out))
        return d != (b.d + 2) % 4;
    return d == b.d;
}
bool directAllowed(const Body& a, const Body& b) {
    if (a.junction() || b.junction()) return true;
    if (b.type == BodyType::OutPin)
        return directMode != DirectMode::None &&
               (a.type == BodyType::Wall || a.type == BodyType::Facility ||
                a.type == BodyType::CorePort);
    if (a.type == BodyType::InPin)
        return directMode == DirectMode::Both &&
               (b.type == BodyType::Facility || b.type == BodyType::CorePort);
    return false;
}
// Count usable machine mouths independently of temporary track assignment.
// A directly adjacent edge transport is a valid first or last cell.
double contactPenalty(const State& s) {
    vector<int> occupant(gridSize, -2);
    for (int y = low; y < high; y++)
        fill(occupant.begin() + at(0, y), occupant.begin() + at(xmax, y), -1);
    for (int i = 0; i < (int)s.body.size(); ++i) {
        const auto& b = s.body[i];
        if (!b.occupiesLand()) continue;
        for (int y = b.y; y <= b.y2(); ++y)
            for (int x = b.x; x <= b.x2(); ++x) occupant[at(x, y)] = i;
    }
    vector<array<int, 2>> degree(s.body.size());
    for (auto& n : s.nets) {
        degree[n.a][1]++;
        degree[n.b][0]++;
    }
    int deficit = 0;
    for (int i = 0; i < (int)s.body.size(); ++i) {
        const auto& b = s.body[i];
        if (b.type != BodyType::Facility) continue;
        for (int out = 0; out <= 1; ++out) {
            if (!degree[i][out]) continue;
            int d = out ? b.d : (b.d + 2) % 4, open = 0;
            for (int c : ports(b, out)) {
                int adj = c + dx[d], j = occupant[adj];
                bool extPin = false;
                if (j == -2 && ((out && directMode != DirectMode::None) ||
                                (!out && directMode == DirectMode::Both))) {
                    BodyType wantType = out ? BodyType::OutPin : BodyType::InPin;
                    for (const auto& q : s.body)
                        if (q.type == wantType && q.d == b.d) {
                            auto pp = ports(q, !out);
                            if (find(pp.begin(), pp.end(), adj) != pp.end()) {
                                extPin = true;
                                break;
                            }
                        }
                }
                open += j == -1 || extPin ||
                        (j >= 0 && s.body[j].junction() && acceptsDirection(s.body[j], b.d, !out));
            }
            deficit += max(0, degree[i][out] - open);
        }
    }
    return deficit * 19.;
}
// Retain a routed port if sliding its machine still leaves the same physical
// endpoint. This also transports intact routes inside a group translation.
bool endpointOK(const Body& b, int cell, int d, bool out) {
    if (!acceptsDirection(b, d, out)) return false;
    if (b.junction()) return hits(cell, b);
    // Virtual endpoints lie one cell OUTSIDE the grid, not inside b.
    auto pp = ports(b, out);
    return find(pp.begin(), pp.end(), cell) != pp.end();
}

void countConflicts(State& s) {
    s.conflicts = 0;
    s.congested.clear();
    if (!softRoutes) return;
    vector<unsigned char> axes(gridSize);
    for (int j = 0; j < (int)s.nets.size(); j++) {
        bool bad = false;
        auto& p = s.nets[j].path;
        for (int k = 1; k + 1 < (int)p.size(); k++) {
            int c = p[k], pa = dir(c, p[k - 1]) % 2, pb = dir(c, p[k + 1]) % 2,
                need = (1 << pa) | (1 << pb);
            if (axes[c] & need) {
                s.conflicts += __builtin_popcount(axes[c] & need);
                bad = true;
            }
            axes[c] |= need;
        }
        if (bad) s.congested.push_back(j);
    }
}

double measureRoutes(State& s) {
    s.missing.clear();
    s.length = 0;
    s.crosses = 0;
    vector<unsigned char> used(gridSize);
    double missingDistance = 0;
    for (int j = 0; j < int(s.nets.size()); ++j) {
        const Net& net = s.nets[j];
        if (net.path.empty()) {
            s.missing.push_back(j);
            const Body& a = s.body[net.a];
            const Body& b = s.body[net.b];
            missingDistance += abs(a.x - b.x) + abs(a.y - b.y);
            continue;
        }
        for (int i = 1; i + 1 < int(net.path.size()); ++i) {
            int cell = net.path[i];
            int& depth = s.depths[yy(cell) - low];
            depth = max(depth, xx(cell) + 1);
            if (used[cell]++)
                ++s.crosses;
            else
                ++s.length;
        }
    }
    countConflicts(s);
    return missingDistance;
}

void evaluate(State& s) {
    s.depths.assign(high - low, 0);
    s.unpowered.clear();
    s.poles = 0;
    for (auto& u : s.body)
        if (u.occupiesLand() && u.type != BodyType::Obstacle) {
            for (int y = u.y; y <= u.y2(); y++)
                s.depths[y - low] = max(s.depths[y - low], u.x2() + 1);
            if (u.type == BodyType::Pole) ++s.poles;
        }
    if (!ignorePower) {
        for (int i = 0; i < (int)s.body.size(); i++)
            if (s.body[i].type == BodyType::Facility) {
                bool ok = false;
                for (auto& p : s.body)
                    if (p.type == BodyType::Pole && supplies(p, s.body[i])) {
                        ok = true;
                        break;
                    }
                if (!ok) s.unpowered.push_back(i);
            }
    }

    double missDist = measureRoutes(s);
    s.rowDepthSum = accumulate(s.depths.begin(), s.depths.end(), 0);
    s.score = .05 * s.rowDepthSum + weights.length * s.length + weights.cross * s.crosses +
              weights.poles * s.poles + (intensive ? contactPenalty(s) : 0) +
              weights.miss * s.missing.size() + weights.power * s.unpowered.size() + missDist * .5 +
              conflictWeight * s.conflicts;
}

vector<int> ports(const Body& u, bool output) {
    int d = output ? u.d : (u.d + 2) % 4;
    vector<int> pts;
    if (d % 2) {
        int x = d == 1 ? u.x2() : u.x;
        for (int y = u.y; y <= u.y2(); y++) pts.push_back(at(x, y));
    } else {
        int y = d == 2 ? u.y2() : u.y;
        for (int x = u.x; x <= u.x2(); x++) pts.push_back(at(x, y));
    }
    // Boundary contracts describe a span of exterior endpoint cells.
    // Their inner neighbours are ordinary wire cells in the A* search.
    if (u.virtualPin()) {
        int outward = output ? (u.d + 2) % 4 : u.d;
        for (int& c : pts) c += dx[outward];
    }
    if (u.type == BodyType::Wall) {
        int middle = pts[pts.size() / 2];
        return {middle};
    }
    return pts;
}
struct Node {
    int f, g, v;
    bool operator<(const Node& o) const { return f == o.f ? g < o.g : f > o.f; }
};
struct Router {
    vector<int> best, prev, stamp, goal;
    int epoch = 0;
    Router() : best(gridSize * 4), prev(gridSize * 4), stamp(gridSize * 4), goal(gridSize) {}

    // Junctions can touch another port without a separate belt cell.
    bool direct(Net& n, const Body& a, const Body& b, Grid& g, int sourceDir) {
        auto outs = ports(a, true);
        auto inputs = ports(b, false);
        for (int k = 0; k < (a.type == BodyType::Splitter ? 4 : 1); ++k) {
            int d = (sourceDir + k) % 4;
            if (!acceptsDirection(a, d, true) || !acceptsDirection(b, d, false)) continue;
            shuffle(outs.begin(), outs.end(), rng);
            for (int c : outs) {
                int e = c + dx[d];
                if (find(inputs.begin(), inputs.end(), e) == inputs.end()) continue;
                if (g.hasPort(c, d) || g.hasPort(e, (d + 2) % 4)) continue;
                n.path = {c, e};
                g.add(n.path);
                return true;
            }
        }

        return false;
    }
    struct TargetBounds {
        int xmin = xmax, xhi = -1, ymin = high, yhi = low - 1;
        int distance(int cell) const {
            int x = xx(cell), y = yy(cell);
            return 10 * (max({0, xmin - x, x - xhi}) + max({0, ymin - y, y - yhi}));
        }
    };
    bool markTargets(const Body& b, int toDir, const Grid& g, TargetBounds& bounds) {
        ++epoch;
        for (int c : ports(b, false)) {
            if (g.hasPort(c, (toDir + 2) % 4)) continue;
            int e = c - dx[toDir];
            if (g.mask[e] < 0) continue;
            goal[e] = epoch;
            bounds.xmin = min(bounds.xmin, xx(e));
            bounds.xhi = max(bounds.xhi, xx(e));
            bounds.ymin = min(bounds.ymin, yy(e));
            bounds.yhi = max(bounds.yhi, yy(e));
        }
        return bounds.xhi >= bounds.xmin;
    }
    bool finish(Net& n, Grid& g, int e, int v, int sourceDir) {
        vector<int> p{e};
        for (int t = v; t >= 0; t = prev[t]) p.push_back(t / 4);
        p.push_back(p.back() - dx[sourceDir]);
        reverse(p.begin(), p.end());
        // A path intersecting itself would introduce an unintended local channel.
        if (p.size() > 6) {
            auto check = p;
            sort(check.begin(), check.end());
            if (adjacent_find(check.begin(), check.end()) != check.end()) return false;
        }
        n.path = move(p);
        g.add(n.path);
        return true;
    }

    priority_queue<Node> startQueue(const Body& a, int sourceDir, const Grid& g,
                                    const TargetBounds& targets) {
        priority_queue<Node> queue;
        // Random permutations change tie breaking without changing legal port directions.
        auto starts = ports(a, true);
        shuffle(starts.begin(), starts.end(), rng);
        for (int c : starts) {
            if (g.hasPort(c, sourceDir)) continue;
            int e = c + dx[sourceDir];
            if (g.mask[e] < 0) continue;
            int v = e * 4 + sourceDir;
            stamp[v] = epoch;
            best[v] = 0;
            prev[v] = -1;
            queue.push({targets.distance(e) + ri(4), 0, v});
        }
        return queue;
    }

    bool route(State& s, int j, Grid& g, int noise) {
        Net& n = s.nets[j];
        auto& a = s.body[n.a];
        auto& b = s.body[n.b];
        int sourceDir = a.d;
        if (a.type == BodyType::Splitter) sourceDir = (sourceDir + 4 + ri(3) - 1) % 4;
        if (directAllowed(a, b) && direct(n, a, b, g, sourceDir)) return true;
        int toDir = b.d;
        if (b.type == BodyType::Merger) toDir = (toDir + 4 + ri(3) - 1) % 4;
        TargetBounds targets;
        if (!markTargets(b, toDir, g, targets)) return false;

        auto queue = startQueue(a, sourceDir, g, targets);
        return search(s, n, g, queue, targets, sourceDir, toDir, noise);
    }

    bool search(const State& s, Net& n, Grid& g, priority_queue<Node>& queue,
                const TargetBounds& targets, int sourceDir, int toDir, int noise) {
        int collisionPenalty = softRoutes ? 24 + ri(110) : 100000;
        int rot = ri(4), crossPenalty = 2 + ri(10), turnPenalty = 1 + ri(8),
            outPenalty = 2 + ri(11);
        while (!queue.empty()) {
            auto [f, cost, v] = queue.top();
            queue.pop();
            if (cost != best[v]) continue;
            int c = v / 4, in = v % 4, occ = g.mask[c];
            for (int k = 0; k < 4; k++) {
                int d = (k + rot) % 4;
                if (d == (in + 2) % 4) continue;
                int sides = (1 << ((in + 2) % 4)) | (1 << d);
                bool collision = occ && (in != d || (occ & sides) || (occ != 5 && occ != 10));
                if (collision && !softRoutes) continue;
                if (!allowBoundaryBridge && occ &&
                    (xx(c) == 0 || xx(c) == xmax - 1 || yy(c) == low || yy(c) == high - 1))
                    continue;
                int e = c + dx[d];
                if (goal[c] == epoch && d == toDir) {
                    if (finish(n, g, e, v, sourceDir)) return true;
                    continue;
                }
                if (g.mask[e] < 0) continue;
                int extra = 10 + (d != in ? turnPenalty : 0) + (occ ? crossPenalty : 0) +
                            (collision ? collisionPenalty : 0);
                if (noise) extra += ri(noise + 1);
                if (xx(e) >= s.depths[yy(e) - low]) extra += outPenalty;
                int nc = cost + extra, vv = e * 4 + d;
                if (stamp[vv] == epoch && best[vv] <= nc) continue;
                stamp[vv] = epoch;
                best[vv] = nc;
                prev[vv] = v;
                queue.push({nc + targets.distance(e), nc, vv});
            }
        }
        return false;
    }
};
bool bounding(const Body& u) {
    return u.x >= 0 && u.y >= low && u.x2() < xmax && u.y2() < high;
}

// One transform applies to all bodies and previously routed interior paths of a cluster.
struct ClusterTransform {
    int x0, y0, w, h, rotation, shiftX, shiftY;
    bool mirrored;
    ClusterTransform(const State& s, const vector<int>& group) {
        x0 = xmax;
        y0 = high;
        int x1 = 0, y1 = low;
        for (int i : group) {
            auto& b = s.body[i];
            x0 = min(x0, b.x);
            y0 = min(y0, b.y);
            x1 = max(x1, b.x2());
            y1 = max(y1, b.y2());
        }
        w = x1 - x0 + 1;
        h = y1 - y0 + 1;
        rotation = ri(5);
        mirrored = ri(2);
        if (rotation >= 3) {
            rotation = 0;
            if (ri(2)) mirrored = false;
        }
        shiftX = ri(3) - 1;
        shiftY = ri(3) - 1;
        if (ri(5) == 0) {
            shiftX = ri(7) - 3;
            shiftY = ri(7) - 3;
        }
        if (rotation % 2) {
            shiftX += (w - h) / 2;
            shiftY += (h - w) / 2;
        }
    }
    pair<int, int> mapPoint(int x, int y) const {
        x -= x0;
        y -= y0;
        if (mirrored) x = w - 1 - x;
        int px = x, py = y;
        if (rotation == 1) {
            px = h - 1 - y;
            py = x;
        }
        if (rotation == 2) {
            px = w - 1 - x;
            py = h - 1 - y;
        }
        return {x0 + shiftX + px, y0 + shiftY + py};
    }
    void apply(Body& b) const {
        auto [ax, ay] = mapPoint(b.x, b.y);
        auto [bx, by] = mapPoint(b.x2(), b.y2());
        b.x = min(ax, bx);
        b.y = min(ay, by);
        b.d = ((mirrored ? (4 - b.d) % 4 : b.d) + rotation) % 4;
    }
};

struct Search {

    Router router;
    State cur, closest;
    double closestTie = 1e30;
    string prefix;
    int partialDefects = 1000000;
    int iter = 0, changes = 0, feasible = 0, accepted = 0;
    Clock::time_point start = Clock::now();

    int selectNet(const State& s) {
        int j = ri(s.nets.size());
        if (intensive && !s.missing.empty() && ri(3) != 0) j = s.missing[ri(s.missing.size())];
        return j;
    }
    double seconds() { return chrono::duration<double>(Clock::now() - start).count(); }

    vector<int> movable(const State& s) {
        vector<int> result;
        for (int i = 0; i < int(s.body.size()); ++i)
            if (s.body[i].movable()) result.push_back(i);
        return result;
    }

    // Stop at the first fully connected and powered layout.
    void record(const State& s) {
        int defects = s.defects();

        if (intensive && defects &&
            (defects < partialDefects || (defects == partialDefects && s.score < closestTie))) {
            closest = s;
            closestTie = s.score;
        }
        if (defects && defects < partialDefects) {
            partialDefects = defects;
            save(s, prefix + ".partial.state");
            cerr << "partial " << defects << " missing " << s.missing.size() << " unpowered "
                 << s.unpowered.size() << " conflicts " << s.conflicts << "\n";
        }
        if (defects) return;
        feasible++;

        save(s, prefix + ".first.state");
        cerr << "sec " << seconds() << " iter " << iter << " wire " << s.length << "\n";
        save(s, prefix + ".best.state");
    }

    bool placePole(State& s, vector<char>& moved, int id, const Body& u) {
        Body winner = s.body[id];
        double bestCost = 1e20;
        for (int attempt = 0; attempt < 36; attempt++) {
            Body b = s.body[id];
            b.type = BodyType::Pole;
            b.x = u.x - 6 + ri(u.w() + 12);
            b.y = u.y - 6 + ri(u.h() + 12);
            if (!bounding(b) || !supplies(b, u)) continue;
            bool free = true;
            for (auto& q : s.body)
                if (q.type != BodyType::SparePole && overlaps(b, q)) {
                    free = false;
                    break;
                }
            if (!free) continue;
            double cost = rnd() * 7;
            for (int y = b.y; y <= b.y2(); y++) cost += max(0, b.x2() + 1 - s.depths[y - low]);
            for (auto& q : s.body)
                if (q.type == BodyType::Facility && supplies(b, q)) cost -= .25;
            for (int j : s.unpowered)
                if (supplies(b, s.body[j])) cost -= 4;
            if (cost < bestCost) {
                bestCost = cost;
                winner = b;
            }
        }
        if (bestCost > 1e19) return false;
        s.body[id] = winner;
        moved[id] = 1;
        return true;
    }
    bool addPole(State& s, vector<char>& moved) {
        vector<int> empty, targets;
        for (int i = 0; i < (int)s.body.size(); i++) {
            if (s.body[i].type == BodyType::SparePole) empty.push_back(i);
            if (s.body[i].type == BodyType::Facility) targets.push_back(i);
        }
        // Fixed-port and obstacle problems can start without a single pole.
        // Grow the state only when all spare slots are occupied and a real
        // uncovered machine is requesting another pole.
        bool urgent = !s.unpowered.empty();
        if (empty.empty() && urgent && s.poles < int(targets.size())) {
            empty.push_back(s.body.size());
            s.body.push_back({BodyType::SparePole, 1, low, 2, 2, 0});
            moved.push_back(0);
        }
        if (empty.empty() || targets.empty()) return false;
        int id = empty[ri(empty.size())],
            t = urgent ? s.unpowered[ri(s.unpowered.size())] : targets[ri(targets.size())];
        return placePole(s, moved, id, s.body[t]);
    }
    int pickMover(const State& s, const vector<int>& candidates) {
        int id = candidates[ri(candidates.size())];
        if (!s.congested.empty() && ri(4) == 0) {
            auto& n = s.nets[s.congested[ri(s.congested.size())]];
            int e = ri(2) ? n.a : n.b;
            if (s.body[e].type == BodyType::Facility) id = e;
        }
        if (ri(4) == 0 && !s.missing.empty()) {
            auto& n = s.nets[s.missing[ri(s.missing.size())]];
            int e = ri(2) ? n.a : n.b;
            if (s.body[e].type == BodyType::Facility) id = e;
        }
        return id;
    }
    bool translate(State& s, vector<char>& moved, int id, double temp) {
        Body& u = s.body[id];
        int d = ri(4);
        if (ri(7) == 0) d = 3;
        int distance = ri(10) < 7 ? 1 : 2 + ri(temp > 3 ? 7 : 3);
        if (u.type == BodyType::Pole && ri(6) == 0) {
            u.x += ri(15) - 7;
            u.y += ri(17) - 8;
            return bounding(u);
        }
        bool push = ri(100) < 53;
        vector<int> group{id};
        for (int ix = 0; ix < (int)group.size(); ix++) {
            auto& v = s.body[group[ix]];
            v.x += distance * xstep[d];
            v.y += distance * ystep[d];
            if (!bounding(v)) return false;
            if (!push) continue;
            for (int j = 0; j < (int)s.body.size(); j++) {
                if (moved[j] || s.body[j].type == BodyType::SparePole || !overlaps(v, s.body[j]))
                    continue;
                if (!s.body[j].movable()) return false;
                moved[j] = 1;
                group.push_back(j);
            }
        }
        return true;
    }
    bool bodyMove(State& s, vector<char>& moved, double temp) {
        if ((!s.unpowered.empty() && ri(7) == 0) || ri(90) == 0) {
            if (addPole(s, moved)) return true;
        }
        auto candidates = movable(s);
        int id = pickMover(s, candidates);
        if (ri(12) == 0 && !s.unpowered.empty()) {
            auto& u = s.body[s.unpowered[ri(s.unpowered.size())]];
            vector<int> poleIds;
            for (int i = 0; i < (int)s.body.size(); i++)
                if ((s.body[i].type == BodyType::Pole || s.body[i].type == BodyType::SparePole))
                    poleIds.push_back(i);
            if (!poleIds.empty()) {
                id = poleIds[ri(poleIds.size())];
                auto& p = s.body[id];
                p.type = BodyType::Pole;
                p.x = u.x + ri(u.w() + 12) - 6;
                p.y = u.y + ri(u.h() + 12) - 6;
                moved[id] = 1;
                return bounding(p);
            }
        }
        auto& u = s.body[id];
        moved[id] = 1;
        if (u.type == BodyType::Pole && ri(30) == 0) {
            u.type = BodyType::SparePole;
            return true;
        }
        int kind = ri(100);
        if (kind < 12 && (u.type == BodyType::Facility || u.junction())) {
            u.d = (u.d + 1 + ri(3)) % 4;
            return bounding(u);
        }
        // Swap matching footprints. Their orientations can change on later moves.
        if (kind < 16) {
            int j = candidates[ri(candidates.size())];
            auto& b = s.body[j];
            if (j == id || b.w() != u.w() || b.h() != u.h()) return false;
            swap(b.x, u.x);
            swap(b.y, u.y);
            moved[j] = 1;
            return true;
        }
        return translate(s, moved, id, temp);
    }

    int endpointDistance(const State& s, int a, int b) {
        auto& u = s.body[a];
        auto& v = s.body[b];
        int ux = 2 * u.x + u.w() - 1 + xstep[u.d] * (u.w() + 1);
        int uy = 2 * u.y + u.h() - 1 + ystep[u.d] * (u.h() + 1);
        int vx = 2 * v.x + v.w() - 1 - xstep[v.d] * (v.w() + 1);
        int vy = 2 * v.y + v.h() - 1 - ystep[v.d] * (v.h() + 1);
        return abs(ux - vx) + abs(uy - vy);
    }
    void placeNearPort(Body& v, const Body& fixed, bool backward) {
        int from = backward ? (fixed.d + 2) % 4 : fixed.d;
        auto pins = ports(fixed, !backward);
        int cell = pins[ri(pins.size())];
        int flow = (from + (ri(3) == 0 ? 0 : (ri(2) ? 1 : 3))) % 4;
        if (ri(4) == 0) flow = from;
        int gap = ri(5) ? 1 : 2 + ri(2);
        int x = xx(cell) + xstep[from] * gap + xstep[flow],
            y = yy(cell) + ystep[from] * gap + ystep[flow];
        v.d = backward ? (flow + 2) % 4 : flow;
        int side = backward ? v.d : (v.d + 2) % 4;
        if (side % 2) {
            v.x = x - (side == 1 ? v.w() - 1 : 0);
            v.y = y - ri(v.h());
        } else {
            v.x = x - ri(v.w());
            v.y = y - (side == 2 ? v.h() - 1 : 0);
        }
    }

    bool relocate(State& s, int i, const Body& original, const vector<char>& pending) {
        Body old = s.body[i], winner;
        double bestCost = 1e20;
        for (int k = 0; k < 95; k++) {
            Body trial = old;
            int r = k < 70 ? 4 : 9;
            if (k < 20) {
                trial.x = original.x + ri(5) - 2;
                trial.y = original.y + ri(5) - 2;
            } else {
                trial.x += ri(2 * r + 1) - r;
                trial.y += ri(2 * r + 1) - r;
            }
            if (trial.type == BodyType::Facility && ri(7) == 0) trial.d = (trial.d + 1 + ri(3)) % 4;
            if (!bounding(trial)) continue;
            bool free = true;
            for (int j = 0; j < (int)s.body.size(); j++)
                if (!pending[j] && s.body[j].type != BodyType::SparePole &&
                    overlaps(trial, s.body[j])) {
                    free = false;
                    break;
                }
            if (!free) continue;
            double cost = abs(trial.x - old.x) + abs(trial.y - old.y) + rnd() * 4;
            for (int y = trial.y; y <= trial.y2(); y++)
                cost += .6 * max(0, trial.x2() + 1 - s.depths[y - low]);
            if (cost < bestCost) {
                bestCost = cost;
                winner = trial;
            }
        }
        if (bestCost > 1e19) return false;
        s.body[i] = winner;
        return true;
    }

    bool clearSpace(State& s, vector<char>& moved, int root, int anchor, const Body& original) {
        const Body& v = s.body[root];
        vector<int> displaced;
        for (int j = 0; j < (int)s.body.size(); j++)
            if (j != root && s.body[j].type != BodyType::SparePole && overlaps(v, s.body[j])) {
                if ((s.body[j].type != BodyType::Facility && s.body[j].type != BodyType::Pole) ||
                    j == anchor)
                    return false;
                displaced.push_back(j);
                moved[j] = 1;
            }
        if (displaced.empty()) return true;
        if (displaced.size() > 6) return false;
        shuffle(displaced.begin(), displaced.end(), rng);
        // Relocate the obstructing pieces into nearby vacancies, including the
        // old root footprint. Already settled pieces reserve their physical cells.
        vector<char> pending(s.body.size());
        for (int i : displaced) pending[i] = 1;
        for (int i : displaced) {
            if (!relocate(s, i, original, pending)) return false;
            pending[i] = 0;
        }
        return true;
    }
    bool scatterMove(State& s, vector<char>& moved) {
        auto choices = movable(s);
        int root = choices[ri(choices.size())];
        bool contact = ri(100) < 72;
        int anchor = -1;
        bool backward = false;
        if (contact) {
            int j = selectNet(s);
            if (ri(2)) {
                int alt = selectNet(s);
                if (s.nets[alt].path.size() > s.nets[j].path.size()) j = alt;
            }
            auto& n = s.nets[j];
            backward = s.body[n.a].type == BodyType::Facility && ri(100) < 43;
            root = backward ? n.a : n.b;
            anchor = backward ? n.b : n.a;
        }
        if (s.body[root].type != BodyType::Facility && s.body[root].type != BodyType::Pole)
            return false;
        Body original = s.body[root];
        auto& v = s.body[root];
        if (contact) {
            placeNearPort(v, s.body[anchor], backward);
        } else {
            int range = 3 + ri(8);
            v.x += ri(2 * range + 1) - range;
            v.y += ri(2 * range + 1) - range;
            if (v.type == BodyType::Facility && ri(3) == 0) v.d = (v.d + 1 + ri(3)) % 4;
        }
        if (!bounding(v)) return false;
        moved[root] = 1;
        return clearSpace(s, moved, root, anchor, original);
    }

    void localMatching(State& s, const vector<char>& moved, vector<char>& rip) {
        for (int i = 0; i < (int)s.nets.size(); i++) {
            auto& n = s.nets[i];
            if (!moved[n.a] && !moved[n.b]) continue;
            int bestGain = 0, bestJ = -1;
            for (int j = 0; j < (int)s.nets.size(); j++) {
                auto& m = s.nets[j];
                if (n.mat != m.mat || n.a == m.a || n.b == m.b) continue;
                int gain = endpointDistance(s, n.a, n.b) + endpointDistance(s, m.a, m.b) -
                           endpointDistance(s, n.a, m.b) - endpointDistance(s, m.a, n.b);
                if (gain > bestGain) {
                    bestGain = gain;
                    bestJ = j;
                }
            }
            if (bestJ >= 0) {
                swap(n.b, s.nets[bestJ].b);
                rip[i] = rip[bestJ] = 1;
            }
        }
    }
    vector<int> selectCluster(const State& s, vector<char>& moved) {
        auto choices = movable(s);
        int root = choices[ri(choices.size())];
        auto& anchor = s.body[root];
        vector<int> group{root};
        moved[root] = 1;
        if (ri(2)) {
            int goal = 2 + ri(7);
            while ((int)group.size() < goal) {
                vector<int> next;
                for (auto& n : s.nets)
                    if (moved[n.a] != moved[n.b]) {
                        int j = moved[n.a] ? n.b : n.a;
                        if (s.body[j].type == BodyType::Facility) next.push_back(j);
                    }
                if (next.empty()) break;
                int j = next[ri(next.size())];
                moved[j] = 1;
                group.push_back(j);
            }
        } else {
            int left = anchor.x - ri(7), top = anchor.y - ri(8);
            int right = anchor.x2() + ri(8), bottom = anchor.y2() + ri(9);
            for (int j : choices) {
                auto& b = s.body[j];
                int cx = b.x + b.w() / 2, cy = b.y + b.h() / 2;
                if (!moved[j] && left <= cx && cx <= right && top <= cy && cy <= bottom) {
                    moved[j] = 1;
                    group.push_back(j);
                }
            }
        }
        return group;
    }

    bool clusterMove(State& s, vector<char>& moved, vector<char>& keep) {
        const auto group = selectCluster(s, moved);
        if (group.size() < 2) return false;
        ClusterTransform transform(s, group);
        for (int i : group) {
            transform.apply(s.body[i]);
            if (!bounding(s.body[i])) return false;
        }
        for (int j = 0; j < (int)s.nets.size(); j++) {
            auto& n = s.nets[j];
            if (!moved[n.a] || !moved[n.b] || n.path.empty()) continue;
            vector<int> path;
            bool ok = true;
            for (int c : n.path) {
                auto [x, y] = transform.mapPoint(xx(c), yy(c));
                if (x < 0 || x >= xmax || y < low || y >= high) {
                    ok = false;
                    break;
                }
                path.push_back(at(x, y));
            }
            if (ok) {
                n.path = move(path);
                keep[j] = 1;
            }
        }
        return true;
    }
    bool legalPath(const Grid& g, const vector<int>& p) {
        if (p.size() < 2) return false;
        if (g.hasPort(p.front(), dir(p.front(), p[1]))) return false;
        int m = int(p.size());
        if (g.hasPort(p[m - 1], dir(p[m - 1], p[m - 2]))) return false;
        for (int k = 1; k + 1 < (int)p.size(); k++) {
            int occ = g.mask[p[k]];
            if (!occ) continue;
            if (!allowBoundaryBridge &&
                (xx(p[k]) == 0 || xx(p[k]) == xmax - 1 || yy(p[k]) == low || yy(p[k]) == high - 1))
                return false;
            if (occ < 0 || occ == 15) return false;
            int sides = (1 << dir(p[k], p[k - 1])) | (1 << dir(p[k], p[k + 1]));
            if (!((sides == 5 && occ == 10) || (sides == 10 && occ == 5))) return false;
        }
        return true;
    }
    void ripupRepair(State& s, int broken) {
        // First find a physical route with a random subset of the other belts
        // protected. Displace only the tracks that conflict with that route.
        auto& net = s.nets[broken];
        if (!net.path.empty()) return;
        Grid trial(s);
        int protect = ri(75);
        for (int j = 0; j < (int)s.nets.size(); j++)
            if (j != broken && ri(100) < protect) trial.add(s.nets[j].path);
        if (!router.route(s, broken, trial, ri(16))) return;
        vector<int> occupied(gridSize), conflicts;
        for (int k = 1; k + 1 < (int)net.path.size(); k++) {
            int c = net.path[k];
            occupied[c] = (1 << dir(c, net.path[k - 1])) | (1 << dir(c, net.path[k + 1]));
        }
        for (int j = 0; j < (int)s.nets.size(); j++)
            if (j != broken) {
                auto& p = s.nets[j].path;
                for (int k = 1; k + 1 < (int)p.size(); k++) {
                    int c = p[k], occ = occupied[c];
                    if (!occ) continue;
                    int mask = (1 << dir(c, p[k - 1])) | (1 << dir(c, p[k + 1]));
                    if (!((occ == 5 && mask == 10) || (occ == 10 && mask == 5))) {
                        conflicts.push_back(j);
                        break;
                    }
                }
            }
        if (conflicts.size() > 7) {
            net.path.clear();
            return;
        }
        for (int j : conflicts) s.nets[j].path.clear();
        Grid cleaned(s);
        for (auto& n : s.nets) cleaned.add(n.path);
        shuffle(conflicts.begin(), conflicts.end(), rng);
        for (int j : conflicts) router.route(s, j, cleaned, ri(12));
    }

    void retainRoutes(State& s, const vector<char>& moved, vector<char>& keep) {

        for (int j = 0; j < (int)s.nets.size(); ++j) {
            auto& n = s.nets[j];
            if (n.path.size() < 2 || keep[j] || (!moved[n.a] && !moved[n.b])) continue;
            auto& a = s.body[n.a];
            auto& b = s.body[n.b];
            for (auto [sx, sy] : {pair{0, 0}, pair{a.x - cur.body[n.a].x, a.y - cur.body[n.a].y},
                                  pair{b.x - cur.body[n.b].x, b.y - cur.body[n.b].y}}) {
                int offset = sy * stride + sx;
                // Only the routed interior must stay within the frame.
                // Endpoint positions are validated by their own port sets.
                bool inside = all_of(n.path.begin() + 1, n.path.end() - 1, [&](int c) {
                    return xx(c) + sx >= 0 && xx(c) + sx < xmax && yy(c) + sy >= low &&
                           yy(c) + sy < high;
                });
                if (!inside) continue;
                int first = n.path.front() + offset, last = n.path.back() + offset;
                if (!endpointOK(a, first, dir(n.path[0], n.path[1]), true) ||
                    !endpointOK(b, last, dir(n.path[n.path.size() - 2], n.path.back()), false))
                    continue;
                for (int& c : n.path) c += offset;
                keep[j] = 1;
                break;
            }
        }
    }
    bool changePlacement(State& s, double temp, int op, vector<char>& moved, vector<char>& keep,
                         vector<char>& rip) {

        if (op < 9) {
            if (!scatterMove(s, moved)) return false;
        } else if (op < 19) {
            if (!clusterMove(s, moved, keep)) return false;
        } else if (!bodyMove(s, moved, temp))
            return false;
        for (int i = 0; i < (int)s.body.size(); i++)
            if (moved[i] && s.body[i].type != BodyType::SparePole)
                for (int j = 0; j < (int)s.body.size(); j++) {
                    if (i == j || s.body[j].type == BodyType::SparePole) continue;
                    if (overlaps(s.body[i], s.body[j])) return false;
                }
        if (intensive) retainRoutes(s, moved, keep);
        if (op < 9 || ri(6) == 0) localMatching(s, moved, rip);
        return true;
    }

    bool swapSinks(State& s, vector<char>& rip) {
        int i = selectNet(s);
        auto& n = s.nets[i];
        vector<int> choices;
        for (int j = 0; j < (int)s.nets.size(); j++) {
            auto& u = s.nets[j];
            if (n.mat == u.mat && u.a != n.a && u.b != n.b) choices.push_back(j);
        }
        if (choices.empty()) return false;
        int j = choices[ri(choices.size())];
        swap(n.b, s.nets[j].b);
        rip[i] = rip[j] = 1;
        return true;
    }

    void removeRoutes(State& s, vector<char>& rip) {
        int i = selectNet(s);
        if (!s.congested.empty() && ri(3) != 0) i = s.congested[ri(s.congested.size())];
        if (!s.missing.empty() && ri(3) != 0) i = s.missing[ri(s.missing.size())];
        rip[i] = 1;
        if (ri(4) == 0) {
            auto& u = s.body[s.nets[i].a];
            int rad = 2 + ri(7);
            for (int j = 0; j < (int)s.nets.size(); j++)
                if (ri(3) != 0)
                    for (int c : s.nets[j].path) {
                        if (abs(xx(c) - u.x) + abs(yy(c) - u.y) < rad) {
                            rip[j] = 1;
                            break;
                        }
                    }
        }
    }
    void reroute(State& s, const vector<char>& moved, const vector<char>& keep, vector<char>& rip) {
        vector<int> todo;
        Grid g(s);
        for (int j = 0; j < (int)s.nets.size(); j++) {
            auto& n = s.nets[j];
            if ((!keep[j] && (moved[n.a] || moved[n.b])) || n.path.empty()) rip[j] = 1;
            if (!rip[j] && !legalPath(g, n.path)) {
                if (!softRoutes || ri(4) == 0)
                    rip[j] = 1;
                else
                    for (int k = 1; k + 1 < (int)n.path.size(); k++)
                        if (g.mask[n.path[k]] < 0) {
                            rip[j] = 1;
                            break;
                        }
            }
            if (rip[j]) {
                todo.push_back(j);
                n.path.clear();
            } else
                g.add(n.path);
        }
        shuffle(todo.begin(), todo.end(), rng);
        int noise = ri(3) == 0 ? ri(12) : 0;
        vector<int> broken;
        for (int j : todo)
            if (!router.route(s, j, g, noise)) broken.push_back(j);
        if (!broken.empty() && ri(100) < 62) {
            ripupRepair(s, broken[ri(broken.size())]);
        }
    }
    bool propose(State& s, double temp) {
        vector<char> moved(s.body.size()), rip(s.nets.size()), keep(s.nets.size());
        int op = ri(100);
        if (s.nets.empty()) op = 42;
        if (op < 72 &&
            none_of(s.body.begin(), s.body.end(), [](const Body& b) { return b.movable(); }))
            op = 80;
        if (op < 72) {
            if (!changePlacement(s, temp, op, moved, keep, rip)) return false;
        } else if (op < 78) {
            if (!swapSinks(s, rip)) return false;
        } else {
            removeRoutes(s, rip);
        }
        reroute(s, moved, keep, rip);
        evaluate(s);
        ++changes;
        return true;
    }

    // 旧搜索在每轮开始时先试抽一组参数，再覆盖成固定权重。
    // 抽样推进随机数流，删掉或交换顺序都会改变同种子的下一次提案。
    // 唯一沿用抽样值的是临时冲突的代价。
    void startPhase(int cycle, bool unfinished) {
        if (intensive && cycle && !closest.body.empty() && ri(100) < 85) cur = closest;

        if (cycle > 0 && ri(3) != 0) {
            ri(high - low);
            ri(high - low);
            rnd();
            if (ri(3) == 0) {
                rnd();
                ri(2);
            }
        }
        conflictWeight = 10 + rnd() * 25;
        if (unfinished && ri(4) != 0)
            rnd();
        else if (ri(3) == 0)
            rnd();
        if (ri(4) == 0 || ri(2)) rnd();
        ri(5);
        if (ri(4) == 0) rnd();
        ri(2);
        rnd();
        ri(2);
        rnd();
        rnd();
        rnd();

        weights.length = .18;
        weights.cross = .1;
        weights.miss = 85;
        weights.power = 64;
        evaluate(cur);
    }

    void run(State init, double budget, double initialTemperature, double phase) {
        evaluate(init);
        Grid grid(init);
        for (auto& net : init.nets) grid.add(net.path);
        for (int j : init.missing) router.route(init, j, grid, 0);
        evaluate(init);
        const bool unfinished = !init.missing.empty();
        cur = move(init);
        record(cur);
        int cycle = -1, sinceRestart = 0;
        while (seconds() < budget && !feasible) {
            double now = seconds(), pos = fmod(now, phase) / phase;
            if (int(now / phase) != cycle) {
                cycle = int(now / phase);
                sinceRestart = 0;
                startPhase(cycle, unfinished);
                cerr << "phase " << cycle << " sec " << int(now) << " accepted " << accepted
                     << " proposals " << changes << " steps " << iter << "\n";
            }
            static constexpr array<double, 3> repairTemperatures = {24., 11., 36.};
            const double temp =
                intensive ? repairTemperatures[cycle % repairTemperatures.size()] * pow(.09, pos)
                          : initialTemperature * pow(.025, pos);
            State proposal = cur;
            ++iter;
            if (!propose(proposal, temp)) continue;
            record(proposal);
            double delta = proposal.score - cur.score +
                           min(intensive ? 8. : 85., sinceRestart * .002) *
                               (proposal.defects() - cur.defects());
            if (delta <= 0 || rnd() < exp(-delta / temp)) {
                cur = move(proposal);
                ++accepted;
            }
            ++sinceRestart;
        }
        cerr << "ITERATIONS " << iter << " FEASIBLE " << feasible << "\n";
        if (!feasible) {
            cerr << "last state: " << cur.missing.size() << " unrouted, " << cur.unpowered.size()
                 << " unpowered; " << cur.conflicts << " track conflicts; routes";
            for (int j : cur.missing) cerr << " " << j;
            cerr << "\n";
            save(cur, prefix + ".unresolved.state");
        }
    }
};

void preparePoles(State& s) {
    int active = 0, spare = 0;
    for (auto& b : s.body) {
        active += b.type == BodyType::Pole;
        spare += b.type == BodyType::SparePole;
    }
    for (int i = spare; i < max(2, active / 2 + 1); ++i)
        s.body.push_back({BodyType::SparePole, 1, low, 2, 2, 0});
}

void readRules() {
    intensive = getenv("REAL_REPAIR") != nullptr;
    if (const char* mode = getenv("REAL_DIRECT_MODE")) {
        string value(mode);
        if (value == "none")
            directMode = DirectMode::None;
        else if (value == "out_only")
            directMode = DirectMode::OutOnly;
    }
    if (const char* allow = getenv("REAL_BOUNDARY_BRIDGE"))
        allowBoundaryBridge = string(allow) != "0";
    ignorePower = getenv("REAL_IGNORE_POWER") != nullptr;
}

int main(int argc, char** argv) {
#ifdef __linux__
    // A cancelled solver must not leave a router writing into its former work directory.
    if (const char* parent = std::getenv("ZMD_ROUTER_PARENT_PID")) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) != 0 ||
            getppid() != std::strtol(parent, nullptr, 10)) {
            return 1;
        }
    }
#endif

    if (argc != 8) {
        cerr << "router STATE OUTPUT_PREFIX SEED SECONDS INITIAL_TEMPERATURE PHASE_SECONDS "
                "ALLOW_CONFLICTS\n";
        return 2;
    }
    readRules();
    State s = readState(argv[1]);
    rng.seed(stoul(argv[3]));
    softRoutes = stoi(argv[7]) != 0;
    cerr << "temporary track conflicts " << softRoutes << "\n";
    preparePoles(s);
    Search search;
    search.prefix = argv[2];
    search.run(move(s), stod(argv[4]), stod(argv[5]), stod(argv[6]));
}