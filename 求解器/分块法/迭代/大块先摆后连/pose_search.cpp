// Stochastic proposals only. Exact placement and all proofs stay in CP-SAT.
#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <iostream>
#include <map>
#include <random>
#include <set>
#include <vector>
using namespace std;
struct Pose {
  int x, y, d;
};
struct Unit {
  int w, h;
};
struct Mouth {
  int unit, side, tag, src, n;
  vector<int> cells;
};
struct Region {
  vector<bool> inside;
  vector<pair<int, int>> boundary;
};
struct Stats {
  int missing = 0, unpowered = 0, overlap = 0, direct_pairs = 0,
      direct_distance = 0, cut_excess = 0, blocked = 0;
};
struct Search {
  int w, h, count, seed, area, ntags = 0;
  double seconds;
  mt19937 rng;
  vector<Unit> units;
  vector<Pose> state;
  vector<int> background, occ, queue, dist;
  vector<Mouth> mouths;
  vector<Region> cuts;
  vector<vector<int>> available, opposites, partners;
  vector<array<int, 2>> center;
  vector<vector<unsigned char>> permitted, exposed;
  vector<int> roles;
  using Poses = vector<array<int, 4>>;
  vector<pair<Poses, vector<int>>> nogoods;
  Stats stats;
  int pick(int n) { return uniform_int_distribution<int>(0, n - 1)(rng); }
  int width(int i) const { return state[i].d % 2 ? units[i].h : units[i].w; }
  int height(int i) const { return state[i].d % 2 ? units[i].w : units[i].h; }
  void clamp(int i) {
    if (i < count && (width(i) > w || height(i) > h))
      state[i].d ^= 1;
    state[i].x = std::clamp(state[i].x, 0, w - width(i));
    state[i].y = std::clamp(state[i].y, 0, h - height(i));
  }
  int virtual_id(int c, int side) const { return area + 4 * c + side; }
  void ports(int j) {
    const auto &m = mouths[j];
    auto &vs = available[j];
    vs.clear();
    int cx = 0, cy = 0, sites = 0;
    auto add = [&](int x, int y, int d) {
      cx += x;
      cy += y;
      sites++;
      if (x >= 0 && y >= 0 && x < w && y < h) {
        int c = y * w + x;
        if (!occ[c])
          vs.push_back(c);
        if (m.unit < 0 && !m.src && d >= 0 && exposed[m.tag][4 * c + d])
          vs.push_back(virtual_id(c, d));
      } else if (m.unit >= 0 && m.src) {
        int c = std::clamp(y, 0, h - 1) * w + std::clamp(x, 0, w - 1);
        if (permitted[m.tag][4 * c + d]) {
          exposed[m.tag][4 * c + d] = 1;
          vs.push_back(virtual_id(c, d));
        }
      }
    };
    if (m.unit < 0) {
      for (int c : m.cells)
        add(c % w, c / w, m.side);
    } else {
      auto p = state[m.unit];
      int d = (p.d + m.side) % 4;
      int a = width(m.unit), b = height(m.unit);
      if (d % 2)
        for (int t = 0; t < b; t++)
          add(p.x + (d == 1 ? a : -1), p.y + t, d);
      else
        for (int t = 0; t < a; t++)
          add(p.x + t, p.y + (d == 2 ? b : -1), d);
    }
    center[j] = {cx / max(1, sites), cy / max(1, sites)};
    stats.missing += max(0, m.n - int(vs.size()));
  }
  int region_excess(const Region &r) const {
    int capacity = 0;
    for (auto [a, b] : r.boundary)
      capacity += !occ[a] && !occ[b];
    vector<int> lo(ntags), hi(ntags);
    for (size_t j = 0; j < mouths.size(); j++) {
      const auto &m = mouths[j];
      int inside = 0;
      for (int c : available[j])
        inside += c < area && r.inside[c];
      int least = max(0, m.n - (int(available[j].size()) - inside)),
          most = min(m.n, inside);
      lo[m.tag] += m.src ? least : -most;
      hi[m.tag] += m.src ? most : -least;
    }
    int need = 0;
    for (int t = 0; t < ntags; t++)
      need += max({0, lo[t], -hi[t]});
    return max(0, need - capacity);
  }
  double score(bool flood) {
    stats = {};
    occ = background;
    double cost = 0;
    for (int i = 0; i < int(state.size()); i++) {
      auto p = state[i];
      if (i >= count && !p.d)
        continue;
      for (int y = p.y; y < p.y + height(i); y++)
        for (int x = p.x; x < p.x + width(i); x++)
          stats.overlap += (occ[y * w + x]++ != 0);
      if (i >= count)
        cost += 2;
    }
    for (int i = 0; i < count; i++) {
      auto u = state[i];
      int gap = w + h;
      for (int j = count; j < int(state.size()); j++) {
        auto p = state[j];
        if (!p.d)
          continue;
        int dx = max({0, u.x - 6 - p.x, p.x - u.x - width(i) - 4});
        int dy = max({0, u.y - 6 - p.y, p.y - u.y - height(i) - 4});
        gap = min(gap, dx + dy);
      }
      stats.unpowered += gap > 0;
      cost += gap * 12;
    }
    // Producer mouths precede fixed facilities and public endpoints in the
    // protocol.
    for (auto &flags : exposed)
      fill(flags.begin(), flags.end(), 0);
    for (int j = 0; j < int(mouths.size()); j++)
      ports(j);
    vector<int> virtual_targets(4 * area, -1);
    for (size_t j = 0; j < mouths.size(); j++) {
      int nearest = w + h;
      for (int c : available[j])
        if (c >= area)
          virtual_targets[c - area] = int(j);
      bool direct = false;
      for (int k : opposites[j]) {
        for (int c : available[k])
          if (c >= area && virtual_targets[c - area] == int(j))
            direct = true;
        nearest = min(nearest, abs(center[j][0] - center[k][0]) +
                                   abs(center[j][1] - center[k][1]));
      }
      if (direct) {
        nearest = 0;
        stats.direct_pairs += mouths[j].unit < 0 && !mouths[j].src;
      }
      if (direct)
        stats.direct_distance += nearest;
      cost += 1.5 * nearest * mouths[j].n;
    }
    for (const auto &r : cuts)
      stats.cut_excess += region_excess(r);
    if (!nogoods.empty()) {
      Poses now;
      for (int i = 0; i < count; i++)
        now.push_back({roles[i], state[i].x, state[i].y, state[i].d});
      sort(now.begin(), now.end());
      set<int> poles;
      for (int j = count; j < int(state.size()); j++)
        if (state[j].d)
          poles.insert(state[j].y * w + state[j].x);
      for (const auto &[wanted, anchors] : nogoods)
        if (now == wanted && includes(poles.begin(), poles.end(),
                                      anchors.begin(), anchors.end()))
          stats.blocked++;
    }
    if (flood) {
      for (auto &group : partners) {
        fill(dist.begin(), dist.end(), -1);
        int front = 0, back = 0;
        for (int j : group)
          if (mouths[j].src)
            for (int c : available[j])
              if (c < area && dist[c] < 0) {
                dist[c] = 0;
                queue[back++] = c;
              }
        while (front < back) {
          int c = queue[front++], x = c % w;
          for (int n : {x ? c - 1 : -1, x + 1 < w ? c + 1 : -1, c - w, c + w})
            if (n >= 0 && n < area && !occ[n] && dist[n] < 0) {
              dist[n] = dist[c] + 1;
              queue[back++] = n;
            }
        }
        for (int j : group)
          if (!mouths[j].src) {
            int length = w + h;
            for (int c : available[j]) {
              if (c >= area)
                length = 0;
              else if (dist[c] >= 0)
                length = min(length, dist[c]);
            }
            cost += 2 * length * mouths[j].n;
          }
      }
    }
    return cost + 160 * stats.overlap + 70 * stats.missing +
           150 * stats.unpowered + 100 * (stats.cut_excess + stats.blocked);
  }
  void read() {
    int groups, obstacles, poles, nslots, ncuts, nblocked, warm;
    cin >> w >> h >> count >> groups >> obstacles >> seed >> seconds >> poles >>
        nslots >> ncuts >> nblocked;
    area = w * h;
    rng.seed(seed);
    units.resize(count + poles, {2, 2});
    state.resize(units.size());
    roles.resize(count);
    for (int i = 0; i < count; i++)
      cin >> units[i].w >> units[i].h >> roles[i];
    background.resize(area);
    queue.resize(area);
    dist.resize(area);
    for (int i = 0, c; i < obstacles; i++) {
      cin >> c;
      background.at(c) = 1;
    }
    mouths.resize(groups);
    map<int, vector<int>> tags;
    for (int i = 0; i < groups; i++) {
      auto &m = mouths[i];
      int n;
      cin >> m.unit >> m.side >> m.tag >> m.src >> m.n >> n;
      m.cells.resize(n);
      for (auto &c : m.cells)
        cin >> c;
      tags[m.tag].push_back(i);
      ntags = max(ntags, m.tag + 1);
    }
    permitted.assign(ntags, vector<unsigned char>(4 * area));
    exposed = permitted;
    for (int i = 0, c, d, t; i < nslots; i++) {
      cin >> c >> d >> t;
      permitted.at(t).at(4 * c + d) = 1;
    }
    cuts.resize(ncuts);
    for (auto &r : cuts) {
      int n;
      cin >> n;
      r.inside.resize(area);
      vector<int> cells(n);
      for (int &c : cells) {
        cin >> c;
        r.inside.at(c) = true;
      }
      for (int c : cells) {
        int x = c % w;
        for (int e : {x ? c - 1 : -1, x + 1 < w ? c + 1 : -1, c - w, c + w})
          if (e >= 0 && e < area && !r.inside[e])
            r.boundary.emplace_back(c, e);
      }
    }
    available.resize(groups);
    center.resize(groups);
    opposites.resize(groups);
    for (auto &[tag, ids] : tags) {
      partners.push_back(ids);
      for (int j : ids)
        for (int k : ids)
          if (mouths[j].src != mouths[k].src)
            opposites[j].push_back(k);
    }
    for (int j = 0; j < nblocked; j++) {
      Poses p(count);
      for (auto &pose : p)
        for (auto &v : pose)
          cin >> v;
      int n;
      cin >> n;
      vector<int> anchors(n);
      for (auto &v : anchors)
        cin >> v;
      sort(p.begin(), p.end());
      sort(anchors.begin(), anchors.end());
      nogoods.emplace_back(p, anchors);
    }
    cin >> warm;
    for (int i = 0; i < int(state.size()); i++) {
      state[i] = {pick(w), pick(h), i < count ? pick(4) : 1};
      if (warm)
        cin >> state[i].x >> state[i].y >> state[i].d;
      clamp(i);
    }
  }
  void run() {
    read();
    using clock = chrono::steady_clock;
    for (int phase = 0; phase < 2 && count && seconds > 0; phase++) {
      auto start = clock::now();
      double budget = seconds * (phase ? .42 : .58);
      double value = score(phase), lowest = value;
      auto best = state;
      for (;;) {
        double progress =
            chrono::duration<double>(clock::now() - start).count() / budget;
        if (progress >= 1)
          break;
        auto old = state;
        int i = pick(state.size()), mode = pick(100);
        if (i >= count && mode < 12)
          state[i].d ^= 1;
        else if (i < count && mode < 22) {
          int j = pick(count);
          swap(state[i], state[j]);
          clamp(j);
        } else if (i < count && mode < 38)
          state[i].d = pick(4);
        else if (mode < 48) {
          state[i].x = pick(w);
          state[i].y = pick(h);
        } else {
          int jump = pick(5) ? 1 : 2 + pick(4);
          (pick(2) ? state[i].x : state[i].y) += pick(2) ? jump : -jump;
        }
        clamp(i);
        double next = score(phase);
        if (next <= value ||
            generate_canonical<double, 32>(rng) <
                exp((value - next) / (45 * pow(.025, progress)))) {
          value = next;
          if (next < lowest) {
            lowest = next;
            best = state;
          }
        } else
          state = old;
      }
      state = best;
    }
    auto score_value = score(true);
    for (auto p : state)
      cout << p.x << " " << p.y << " " << p.d << "\n";
    cout << stats.overlap << " " << stats.unpowered << " " << stats.missing
         << " " << stats.direct_pairs << " " << stats.cut_excess << " "
         << stats.direct_distance << " " << stats.blocked << " " << score_value
         << "\n";
  }
};
int main() {
  Search s;
  s.run();
}
