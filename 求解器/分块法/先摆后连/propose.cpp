// Restarted local search over rectangles only. Distances relax all other cargo.
// No belt variables or saved paths. Every proposed pose still goes through CP.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <iostream>
#include <random>
#include <vector>

using namespace std;
using Clock = chrono::steady_clock;
struct Pose {
  int x, y, d;
};
struct Unit {
  int w, h;
};
struct Mouth {
  int owner, side, tag, source, quantity, slot;
};
struct Face {
  int x0, x1, y0, y1, open;
};
struct Rect {
  int x, y, w, h;
};
struct Search {
  int w, h, n, tags;
  vector<Unit> units;
  vector<Mouth> mouths;
  vector<vector<int>> feeds, sinks;
  vector<Pose> state, best;
  mt19937 gen;
  vector<int> occupied, queue, dist;
  vector<Face> faces;
  vector<Rect> bodies;
  vector<vector<int>> available;
  double best_score;
  bool matched = false;
  vector<vector<int>> supply_lanes, demand_lanes;
  vector<vector<int>> cost;
  vector<int> dual_row, dual_col, match, prev, least, seen;
  int assignment(int tag) {
    const auto &left = supply_lanes[tag], &right = demand_lanes[tag];
    int k = left.size();
    fill(dual_row.begin(), dual_row.end(), 0);
    fill(dual_col.begin(), dual_col.end(), 0);
    fill(match.begin(), match.end(), 0);
    for (int i = 1; i <= k; i++) {
      match[0] = i;
      int j = 0;
      fill(least.begin(), least.end(), 100000);
      fill(seen.begin(), seen.end(), 0);
      do {
        seen[j] = 1;
        int row = match[j], delta = 100000, nj = 0;
        for (int col = 1; col <= k; col++)
          if (!seen[col]) {
            int c = cost[left[row - 1]][right[col - 1]] - dual_row[row] -
                    dual_col[col];
            if (c < least[col]) {
              least[col] = c;
              prev[col] = j;
            }
            if (least[col] < delta) {
              delta = least[col];
              nj = col;
            }
          }
        for (int col = 0; col <= k; col++) {
          if (seen[col]) {
            dual_row[match[col]] += delta;
            dual_col[col] -= delta;
          } else
            least[col] -= delta;
        }
        j = nj;
      } while (match[j]);
      do {
        int next = prev[j];
        match[j] = match[next];
        j = next;
      } while (j);
    }
    return -dual_col[0];
  }
  void flood_from(int id) {
    fill(dist.begin(), dist.end(), -1);
    int a = 0, b = 0;
    for (int c : available[id]) {
      dist[c] = 0;
      queue[b++] = c;
    }
    while (a < b) {
      int c = queue[a++], x = c % w;
      int nb[4] = {x ? c - 1 : -1, x + 1 < w ? c + 1 : -1, c - w, c + w};
      for (int v : nb)
        if (v >= 0 && v < w * h && !occupied[v] && dist[v] < 0) {
          dist[v] = dist[c] + 1;
          queue[b++] = v;
        }
    }
  }
  double matched_cost(bool flood) {
    double score = 0;
    for (int i = 0; i < n; i++)
      if (units[i].w != 2) {
        auto r = bodies[i];
        int miss = w + h;
        for (int j = 0; j < n; j++)
          if (units[j].w == 2) {
            auto p = bodies[j];
            miss = min(miss, max({0, r.x - 6 - p.x, p.x - r.x - r.w - 4}) +
                                 max({0, r.y - 6 - p.y, p.y - r.y - r.h - 4}));
          }
        score += 10 * miss;
      }
    for (int t = 0; t < tags; t++) {
      for (int a : feeds[t]) {
        if (flood)
          flood_from(a);
        for (int b : sinks[t]) {
          int L = rect_dist(faces[a], faces[b]);
          int actual = L;
          if (flood) {
            actual = 24 + L;
            for (int c : available[b])
              if (dist[c] >= 0)
                actual = min(actual, dist[c]);
          }
          cost[a][b] = L + 2 * actual;
        }
      }
      score += assignment(t);
    }
    return score;
  }
  int pick(int k) { return uniform_int_distribution<int>(0, k - 1)(gen); }
  double rand01() { return generate_canonical<double, 32>(gen); }
  Rect rect(int i) const {
    auto [x, y, d] = state[i];
    auto [a, b] = units[i];
    return {x, y, d % 2 ? b : a, d % 2 ? a : b};
  }
  void clamp_pose(int i) {
    Rect r = rect(i);
    if (r.w > w || r.h > h) {
      state[i].d ^= 1;
      r = rect(i);
    }
    state[i].x = clamp(state[i].x, 0, w - r.w);
    state[i].y = clamp(state[i].y, 0, h - r.h);
  }
  // The side is directed from the body to the front cell.
  Face face(Rect r, int d, bool boundary) const {
    int k = boundary ? 0 : 1;
    if (d == 0)
      return {r.x, r.x + r.w - 1, r.y - k, r.y - k, 0};
    if (d == 1)
      return {r.x + r.w - 1 + k, r.x + r.w - 1 + k, r.y, r.y + r.h - 1, 0};
    if (d == 2)
      return {r.x, r.x + r.w - 1, r.y + r.h - 1 + k, r.y + r.h - 1 + k, 0};
    return {r.x - k, r.x - k, r.y, r.y + r.h - 1, 0};
  }
  int rect_dist(Face a, Face b) const {
    return max({0, a.x0 - b.x1, b.x0 - a.x1}) +
           max({0, a.y0 - b.y1, b.y0 - a.y1});
  }
  double measure(bool flood) {
    fill(occupied.begin(), occupied.end(), 0);
    double score = 0;
    for (int i = 0; i < n; i++) {
      Rect r = bodies[i] = rect(i);
      for (int y = r.y; y < r.y + r.h; y++)
        for (int x = r.x; x < r.x + r.w; x++)
          score += 23 * occupied[y * w + x]++;
    }
    for (size_t i = 0; i < mouths.size(); i++) {
      auto [k, d, tag, source, q, slot] = mouths[i];
      Face f = k < 0 ? face({0, 0, w, h}, d, true)
                     : face(bodies[k], (state[k].d + d) % 4, false);
      if (k < 0 && slot >= 0) {
        if (d % 2)
          f.y0 = f.y1 = slot;
        else
          f.x0 = f.x1 = slot;
      }
      auto &opts = available[i];
      opts.clear();
      for (int y = max(0, f.y0); y <= min(h - 1, f.y1); y++)
        for (int x = max(0, f.x0); x <= min(w - 1, f.x1); x++)
          if (!occupied[y * w + x])
            opts.push_back(y * w + x);
      f.open = opts.size();
      faces[i] = f;
      score += 17 * max(0, q - f.open);
    }
    if (matched)
      return score + matched_cost(flood);
    for (int tag = 0; tag < tags; tag++)
      for (int direction = 0; direction < 2; direction++) {
        auto &from = direction ? feeds[tag] : sinks[tag];
        auto &to = direction ? sinks[tag] : feeds[tag];
        if (flood) {
          fill(dist.begin(), dist.end(), -1);
          int a = 0, b = 0;
          for (int j : from)
            for (int c : available[j])
              if (dist[c] < 0) {
                dist[c] = 0;
                queue[b++] = c;
              }
          while (a < b) {
            int c = queue[a++], x = c % w;
            int nb[4] = {x > 0 ? c - 1 : -1, x + 1 < w ? c + 1 : -1, c - w,
                         c + w};
            for (int v : nb)
              if (v >= 0 && v < w * h && !occupied[v] && dist[v] < 0) {
                dist[v] = dist[c] + 1;
                queue[b++] = v;
              }
          }
        }
        for (int j : to) {
          int shortest = 100;
          for (int k : from)
            shortest = min(shortest, rect_dist(faces[j], faces[k]));
          score += 0.8 * mouths[j].quantity * shortest;
          if (flood) {
            int steps = 28 + shortest;
            for (int c : available[j])
              if (dist[c] >= 0)
                steps = min(steps, dist[c]);
            score += 1.3 * mouths[j].quantity * steps;
          }
        }
      }
    return score;
  }
  void mutate() {
    int i = pick(n), kind = pick(100);
    if (kind < 30) {
      int j = pick(n);
      swap(state[i].x, state[j].x);
      swap(state[i].y, state[j].y);
      if (units[i].w == units[j].w && units[i].h == units[j].h && pick(2))
        swap(state[i].d, state[j].d);
      clamp_pose(j);
    } else if (kind < 44)
      state[i].d = pick(4);
    else if (kind < 52) {
      state[i] = {pick(w), pick(h), pick(4)};
    } else if (kind < 60) {
      bool axis = pick(2);
      int threshold = axis ? state[i].y : state[i].x;
      int shift = pick(2) ? 1 : -1;
      for (int j = 0; j < n; j++) {
        auto &z = axis ? state[j].y : state[j].x;
        if (z >= threshold) {
          z += shift;
          clamp_pose(j);
        }
      }
    } else {
      int k = pick(10) < 8 ? 1 : 2 + pick(4);
      (pick(2) ? state[i].x : state[i].y) += pick(2) ? k : -k;
      if (kind > 94)
        state[i].d = pick(4);
    }
    clamp_pose(i);
  }
  void anneal(double seconds, bool flood, double heat) {
    auto start = Clock::now();
    best = state;
    best_score = measure(flood);
    double current = best_score, temperature = heat;
    vector<Pose> previous = state;
    for (int i = 0;; i++) {
      if (i % 64 == 0) {
        double part =
            chrono::duration<double>(Clock::now() - start).count() / seconds;
        if (part >= 1)
          break;
        temperature = heat * pow(0.025, part);
      }
      previous = state;
      mutate();
      double s = measure(flood);
      if (s <= current || rand01() < exp((current - s) / temperature)) {
        current = s;
        if (s < best_score) {
          best_score = s;
          best = state;
        }
      } else
        state = previous;
    }
    state = best;
  }
  void run() {
    int seed, m;
    double seconds;
    cin >> w >> h >> n >> m >> tags >> seed >> seconds;
    gen.seed(seed);
    units.resize(n);
    state.resize(n);
    bodies.resize(n);
    for (auto &u : units)
      cin >> u.w >> u.h;
    mouths.resize(m);
    faces.resize(m);
    available.resize(m);
    feeds.resize(tags);
    sinks.resize(tags);
    for (int i = 0; i < m; i++) {
      auto &t = mouths[i];
      cin >> t.owner >> t.side >> t.tag >> t.source >> t.quantity >> t.slot;
      (t.source ? feeds[t.tag] : sinks[t.tag]).push_back(i);
    }
    int variant = 0;
    if (cin >> variant)
      matched = variant != 0;
    if (matched) {
      int lanes = 1;
      cost.assign(m, vector<int>(m));
      supply_lanes.resize(tags);
      demand_lanes.resize(tags);
      for (int i = 0; i < m; i++) {
        auto v = mouths[i];
        auto &side = v.source ? supply_lanes[v.tag] : demand_lanes[v.tag];
        side.insert(side.end(), v.quantity, i);
        lanes = max(lanes, 1 + int(side.size()));
      }
      for (auto p : {&dual_row, &dual_col, &match, &prev, &least, &seen})
        p->resize(lanes);
    }
    occupied.resize(w * h);
    queue.resize(w * h);
    dist.resize(w * h);
    for (int i = 0; i < n; i++) {
      state[i] = {pick(w), pick(h), pick(4)};
      clamp_pose(i);
    }
    if (matched) {
      int seeded = 0;
      cin >> seeded;
      if (seeded)
        for (int i = 0; i < n; i++) {
          cin >> state[i].x >> state[i].y >> state[i].d;
          clamp_pose(i);
        }
    }
    anneal(seconds * 0.35, false, 25);
    anneal(seconds * 0.65, true, 12);
    for (auto [x, y, d] : state)
      cout << x << " " << y << " " << d << "\n";
  }
};
int main() {
  ios::sync_with_stdio(false);
  Search s;
  s.run();
}
