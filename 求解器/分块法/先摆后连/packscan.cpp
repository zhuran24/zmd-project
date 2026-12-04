// Complete rectangle enumeration in raster order. Empty cells are explicit
// branches. The emitted rectangles have no recipe, direction, or pole attached.
#include <algorithm>
#include <bit>
#include <cstdint>
#include <cstdlib>
#include <iostream>
#ifdef __linux__
#include <csignal>
#include <sys/prctl.h>
#include <unistd.h>
#endif
#include <vector>
using namespace std;
using Row = uint64_t;
struct Type {
  int w, h, left;
  vector<pair<int, int>> limits[2];
};
struct Rect {
  int x, y, w, h, type;
};
struct Scanner {
  int w, h, tier, pins[4], fixed_count;
  long long nodes = 0, leaves = 0;
  vector<Row> body;
  vector<Type> types;
  vector<Rect> placed;
  vector<int> residue;
  vector<pair<int, int>> fixed;
  Row full;
  Row mask(int x, int width) const { return ((Row(1) << width) - 1) << x; }
  bool empty(int x, int y) const {
    return x >= 0 && x < w && y >= 0 && y < h && !(body[y] & (Row(1) << x));
  }
  int open_row(int x, int y, int n) const {
    return y < 0 || y >= h ? 0 : popcount(mask(x, n) & ~body[y]);
  }
  bool front(Rect r) const {
    if (tier == 1)
      return true;
    int top = open_row(r.x, r.y - 1, r.w),
        bottom = open_row(r.x, r.y + r.h, r.w);
    int left = 0, right = 0;
    for (int y = r.y; y < r.y + r.h; y++) {
      left += empty(r.x - 1, y);
      right += empty(r.x + r.w, y);
    }
    const auto &type = types[r.type];
    int dims = r.w == type.w ? 0 : 1;
    // limits are indexed by the actual width/height orientation, signed by axis
    // below
    for (auto [a, b] : type.limits[dims]) {
      if (a > 0) {
        if (top >= a - 1 && bottom >= b)
          return true;
      } else if (left >= -a - 1 && right >= b)
        return true;
    }
    return false;
  }
  bool boundary() const {
    for (auto [x, y] : fixed)
      if (!empty(x, y))
        return false;
    if (open_row(0, 0, w) < pins[0] || open_row(0, h - 1, w) < pins[2])
      return false;
    int l = 0, r = 0;
    for (int j = 0; j < h; j++) {
      l += empty(0, j);
      r += empty(w - 1, j);
    }
    return l >= pins[3] && r >= pins[1];
  }
  bool pole() const {
    for (int y = 1; y < h; y++) {
      Row u = full & ~(body[y - 1] | body[y]);
      if (u & (u >> 1))
        return true;
    }
    return false;
  }
  int row_units(Row u) const {
    int a = 0;
    while (u) {
      u >>= countr_zero(u);
      int len = countr_one(u);
      a += len / 3;
      u >>= len;
    }
    return a;
  }
  bool room(int x, int y) const {
    int need_row = 0, need_both = 0, need_residue = 0;
    for (const auto &t : types) {
      int a = t.w / 3 * t.h, b = t.h / 3 * t.w;
      need_row += min(a, b) * t.left;
      need_both += (a + b) * t.left;
      need_residue += (t.w / 3) * (t.h / 3) * t.left;
    }
    if (*min_element(residue.begin(), residue.end()) < need_residue)
      return false;
    if (x != 0)
      return true;
    int R = 0, C = 0;
    for (int j = y; j < h; j++)
      R += row_units(full & ~body[j]);
    if (R < need_row)
      return false;
    for (int i = 0; i < w; i++) {
      int len = 0;
      for (int j = y; j < h; j++) {
        if (empty(i, j))
          len++;
        else {
          C += len / 3;
          len = 0;
        }
      }
      C += len / 3;
    }
    return C >= need_row && R + C >= need_both;
  }
  void enumerate(int t, int count, int spare) {
    nodes++;
    if (!count) {
      if ((tier >= 2 && !boundary()) || (!placed.empty() && !pole()))
        return;
      leaves++;
      cout << "G " << nodes << " " << placed.size();
      for (Rect r : placed)
        cout << " " << r.x << " " << r.y << " " << r.w << " " << r.h;
      cout << endl;
      char next;
      if (!(cin >> next))
        exit(0);
      return;
    }
    while (t < w * h && !empty(t % w, t / w))
      t++;
    if (t >= w * h)
      return;
    int x = t % w, y = t / w;
    if (!room(x, y))
      return;
    for (int k = 0; k < int(types.size()); k++) {
      auto &type = types[k];
      if (!type.left)
        continue;
      for (int d = 0; d < (type.h != type.w ? 2 : 1); d++) {
        int a = d ? type.h : type.w, b = d ? type.w : type.h;
        if (x + a > w || y + b > h)
          continue;
        Row bits = mask(x, a);
        bool ok = true;
        for (int j = y; j < y + b; j++)
          if (body[j] & bits) {
            ok = false;
            break;
          }
        if (!ok)
          continue;
        Rect r{x, y, a, b, k};
        for (int j = y; j < y + b; j++)
          body[j] |= bits;
        placed.push_back(r);
        ok = all_of(placed.begin(), placed.end(),
                    [&](Rect z) { return front(z); });
        if (ok && (tier == 1 || boundary())) {
          for (int j = y; j < y + b; j++)
            for (int i = x; i < x + a; i++)
              residue[i % 3 + 3 * (j % 3)]--;
          type.left--;
          enumerate(t + 1, count - 1, spare);
          type.left++;
          for (int j = y; j < y + b; j++)
            for (int i = x; i < x + a; i++)
              residue[i % 3 + 3 * (j % 3)]++;
        }
        placed.pop_back();
        for (int j = y; j < y + b; j++)
          body[j] ^= bits;
      }
    }
    if (spare > 0) {
      residue[x % 3 + 3 * (y % 3)]--;
      enumerate(t + 1, count, spare - 1);
      residue[x % 3 + 3 * (y % 3)]++;
    }
  }
  void run() {
    int ng;
    cin >> w >> h >> tier >> ng;
    if (w > 63 || h > 70 || w < 1 || h < 1)
      exit(2);
    full = mask(0, w);
    body.assign(h, 0);
    residue.assign(9, 0);
    for (int j = 0; j < h; j++)
      for (int i = 0; i < w; i++)
        residue[i % 3 + 3 * (j % 3)]++;
    for (int &p : pins)
      cin >> p;
    cin >> fixed_count;
    for (int i = 0; i < fixed_count; i++) {
      int x, y;
      cin >> x >> y;
      fixed.push_back({x, y});
    }
    int count = 0, area = 0;
    types.resize(ng);
    for (auto &type : types) {
      cin >> type.w >> type.h >> type.left;
      count += type.left;
      area += type.w * type.h * type.left;
      for (int j = 0; j < 2; j++) {
        int n;
        cin >> n;
        while (n--) {
          int a, b;
          cin >> a >> b;
          type.limits[j].push_back({a, b});
        }
      }
    }
    enumerate(0, count, w * h - area);
    cout << "END " << nodes << " " << leaves << endl;
  }
};
int main(int argc, char **argv) {
#ifdef __linux__
  if (argc == 2) {
    if (prctl(PR_SET_PDEATHSIG, SIGTERM) != 0)
      return 2;
    if (getppid() != std::strtol(argv[1], nullptr, 10))
      return 0;
  }
#endif
  ios::sync_with_stdio(false);
  Scanner s;
  s.run();
}
