// Reuse the audited residue and row/column bounds. The direct-output face
// test below runs on the original frame, including during partial placement.
#define main staged_packscan_entry
#include "../先摆后连/packscan.cpp"
#undef main
#include <array>
#include <map>
#include <tuple>

struct FaceRequirement {
  int side, inputs, outputs;
  bool direct;
};
struct DirectScan : Scanner {
  int shard = 0, shards = 1, total_count = 0;
  vector<array<vector<FaceRequirement>, 2>> alternatives;

  bool front_ok(Rect r) const {
    int free[4] = {open_row(r.x, r.y - 1, r.w), 0,
                   open_row(r.x, r.y + r.h, r.w), 0};
    for (int yy = r.y; yy < r.y + r.h; ++yy) {
      free[1] += empty(r.x + r.w, yy);
      free[3] += empty(r.x - 1, yy);
    }
    const bool outside[4] = {r.y == 0, r.x + r.w == w, r.y + r.h == h,
                             r.x == 0};
    for (auto q : alternatives[r.type][r.w != types[r.type].w]) {
      if (free[(q.side + 2) % 4] >= q.inputs &&
          (free[q.side] >= q.outputs || (q.direct && outside[q.side])))
        return true;
    }
    return false;
  }

  bool could_power() const {
    Row anchors[70] = {};
    for (int j = 0; j + 1 < h; ++j) {
      Row both = full & ~(body[j] | body[j + 1]);
      anchors[j] = both & (both >> 1);
    }
    for (auto r : placed) {
      int left = max(0, r.x - 6), right = min(w - 2, r.x + r.w + 4);
      if (right < left)
        return false;
      Row xs = mask(left, right - left + 1);
      bool found = false;
      for (int j = max(0, r.y - 6); j <= min(h - 2, r.y + r.h + 4); ++j)
        if (anchors[j] & xs) {
          found = true;
          break;
        }
      if (!found)
        return false;
    }
    return true;
  }

  void visit(int t, int count, int spare) {
    ++nodes;
    if (!count) {
      if (!could_power())
        return;
      ++leaves;
      cout << "G " << nodes << " " << placed.size();
      for (auto r : placed)
        cout << " " << r.x << " " << r.y << " " << r.w << " " << r.h;
      cout << endl;
      char next;
      if (!(cin >> next))
        exit(0);
      return;
    }
    while (t < w * h && !empty(t % w, t / w))
      ++t;
    if (t >= w * h)
      return;
    int x = t % w, y = t / w;
    if (!room(x, y))
      return;
    for (int k = 0; k < (int)types.size(); ++k) {
      auto &type = types[k];
      if (!type.left)
        continue;
      for (int rot = 0; rot < 1 + (type.w != type.h); ++rot) {
        if (placed.empty() && (t + 7 * k + rot) % shards != shard)
          continue;
        int a = rot ? type.h : type.w, b = rot ? type.w : type.h;
        if (x + a > w || y + b > h)
          continue;
        Row bits = mask(x, a);
        bool fits = true;
        for (int j = y; j < y + b; ++j)
          if (body[j] & bits) {
            fits = false;
            break;
          }
        if (!fits)
          continue;
        for (int j = y; j < y + b; ++j)
          body[j] |= bits;
        placed.push_back({x, y, a, b, k});
        if (boundary() &&
            all_of(placed.begin(), placed.end(),
                   [&](Rect r) { return front_ok(r); }) &&
            (count > 5 || could_power())) {
          for (int j = y; j < y + b; ++j)
            for (int i = x; i < x + a; ++i)
              --residue[i % 3 + 3 * (j % 3)];
          --type.left;
          visit(t + 1, count - 1, spare);
          ++type.left;
          for (int j = y; j < y + b; ++j)
            for (int i = x; i < x + a; ++i)
              ++residue[i % 3 + 3 * (j % 3)];
        }
        placed.pop_back();
        for (int j = y; j < y + b; ++j)
          body[j] ^= bits;
      }
    }
    if (spare > 0) {
      --residue[x % 3 + 3 * (y % 3)];
      visit(t + 1, count, spare - 1);
      ++residue[x % 3 + 3 * (y % 3)];
    }
  }

  void solve() {
    int roles;
    cin >> w >> h >> roles >> shard >> shards;
    if (w > 63 || h > 70 || min(w, h) < 1 || shard < 0 || shard >= shards)
      exit(2);
    for (int &v : pins)
      cin >> v;
    int area = 0;
    map<pair<int, int>, int> ids;
    for (int i = 0; i < roles; ++i) {
      int n, a, b, nin, nout, permission[4];
      cin >> n >> a >> b >> nin >> nout;
      for (int &v : permission)
        cin >> v;
      pair<int, int> size = {min(a, b), max(a, b)};
      if (!ids.count(size)) {
        ids[size] = types.size();
        types.push_back({size.first, size.second, 0, {}});
        alternatives.emplace_back();
      }
      int id = ids[size];
      types[id].left += n;
      area += n * a * b;
      total_count += n;
      for (int d = 0; d < 4; ++d) {
        int A = d % 2 ? b : a;
        auto &opts = alternatives[id][A != size.first];
        auto same = find_if(opts.begin(), opts.end(), [&](FaceRequirement q) {
          return q.side == d && q.inputs == nin && q.outputs == nout;
        });
        if (same == opts.end())
          opts.push_back({d, nin, nout, permission[d] != 0});
        else if (permission[d])
          same->direct = true;
      }
    }
    full = mask(0, w);
    body.assign(h, 0);
    residue.assign(9, 0);
    for (int j = 0; j < h; ++j)
      for (int i = 0; i < w; ++i)
        ++residue[i % 3 + 3 * (j % 3)];
    visit(0, total_count, w * h - area);
    cout << "END " << nodes << " " << leaves << endl;
  }
};

int main(int argc, char **argv) {
#ifdef __linux__
  if (argc == 2 && (prctl(PR_SET_PDEATHSIG, SIGTERM) != 0 ||
                    getppid() != strtol(argv[1], nullptr, 10)))
    return 2;
#endif
  ios::sync_with_stdio(false);
  DirectScan s;
  s.solve();
  return 0;
}
