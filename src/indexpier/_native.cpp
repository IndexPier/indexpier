// In-memory inverse of the compressed document blocks in index.py.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace {
using Id = uint32_t;
constexpr Id missing = std::numeric_limits<Id>::max();
constexpr size_t dense_limit = 16 * 1024 * 1024;
constexpr char capsule[] = "indexpier._native.Index";

// Most identifier terms can live entirely inside the hash table. Allocate a
// vector only when a second item arrives. Empty is reserved for the inline
// representation. In vector mode all values (including document 0) are valid.
template<class T, T Empty>
class PostingList {
    T first = Empty;
    std::unique_ptr<std::vector<T>> more;
public:
    size_t size() const { return more ? more->size() : size_t(first != Empty); }
    bool empty() const { return !size(); }
    T *begin() { return more && !more->empty() ? more->data() : &first; }
    const T *begin() const { return more && !more->empty() ? more->data() : &first; }
    T *end() { return begin() + size(); }
    const T *end() const { return begin() + size(); }
    T &operator[](size_t i) { return begin()[i]; }
    T &back() { return *(end() - 1); }

    std::vector<T> &expand() {
        if (!more) {
            more = std::make_unique<std::vector<T>>();
            if (first != Empty) more->push_back(first);
        }
        return *more;
    }

    void push_back(T value) {
        if (!more && first == Empty && value != Empty) first = value;
        else expand().push_back(value);
    }

    void insert(T *where, T value) {
        if (where == end()) return push_back(value);
        const auto i = where - begin();
        auto &v = expand();
        v.insert(v.begin()+i, value);
    }

    void erase(T *where) {
        if (more) more->erase(more->begin() + (where - begin()));
        else first = Empty;
    }

    void shrink_to_fit() {
        if (more) more->shrink_to_fit();
    }
};

struct ScoreCache {
    uint64_t generation = 0;
    double idf = 0;
    bool dense = false;
    std::vector<float> values;
};

// The word on the left owns the sorted (right word, document) keys.
// The high half identifies an interned word, independently of corpus size.
static uint64_t key(Id word, Id doc) {
    return (uint64_t{word} << 32) | doc;
}

enum class Kind { Word, Hangul, Character, Pair };

struct Term {
    const std::string *name;
    Id ordinal;
    Kind type;
    PostingList<Id, 0> rows;  // Packed frequency is always positive.
    std::unique_ptr<std::vector<Id>> wide;
    PostingList<uint64_t, UINT64_MAX> pairs;  // UINT32_MAX is not a valid document ID.
    std::unique_ptr<ScoreCache> cache;
    uint64_t seen = 0;
    Id before = 0, after = 0;

    Term(Id id, Kind type) : name(nullptr), ordinal(id), type(type) {}

    size_t dense_bytes() const {
        return cache && cache->dense ? cache->values.size() * sizeof(float) : 0;
    }

    void pair(Id right, Id doc, bool inserting) {
        const uint64_t value = key(right, doc);
        auto p = std::lower_bound(pairs.begin(), pairs.end(), value);
        if (p != pairs.end() && *p == value) {
            if (!inserting) pairs.erase(p);
        } else if (inserting) {
            pairs.insert(p, value);
        }
    }

    // Append-only fast path. Reuse change() for wide counts and promotion.
    void load(Id doc) {
        const bool repeated = !rows.empty() && (rows.back() >> (wide ? 0 : 8)) == doc;
        if (!wide && doc <= (missing >> 8)) {
            if (!repeated) {
                rows.push_back((doc << 8) | 1);
                return;
            }
            if ((rows.back() & 255) != 255) {
                ++rows.back();
                return;
            }
        }
        before = repeated ? (wide ? wide->back() : rows.back() & 255) : 0;
        after = before + 1;
        change(doc);
    }

    // Pack a 24-bit document ID and an 8-bit frequency into four bytes.
    // Promote just this list if either value outgrows its field. Allocate
    // scores separately, on the first query that needs them.
    void change(Id doc) {
        const auto old_tf = before, tf = after;
        before = after = 0;
        if (old_tf == tf) return;
        if (!wide && (doc > (missing >> 8) || tf > 255)) {
            wide = std::make_unique<std::vector<Id>>();
            rows.expand();  // An unpacked ID can be zero.
            wide->reserve(rows.size() + 1);
            for (auto &r : rows) {
                wide->push_back(r & 255);
                r >>= 8;
            }
        }
        const int shift = wide ? 0 : 8;
        const Id label = wide ? doc : ((doc << 8) | tf);
        if (!old_tf && (rows.empty() || (rows.back() >> shift) < doc)) {
            rows.push_back(label);
            if (wide) wide->push_back(tf);
        } else {
            auto p = std::lower_bound(rows.begin(), rows.end(), doc,
                [shift](Id r, Id n) { return (r >> shift) < n; });
            const auto i = p - rows.begin();
            const bool exists = p != rows.end() && ((*p) >> shift) == doc;
            if (exists != (old_tf != 0) || (exists && (wide ? (*wide)[i] : ((*p) & 255)) != old_tf))
                throw std::invalid_argument("document count mismatch");
            if (!old_tf) {
                rows.insert(p, label);
                if (wide) wide->insert(wide->begin() + i, tf);
            } else if (!tf) {
                rows.erase(p);
                if (wide) wide->erase(wide->begin() + i);
            } else {
                *p = label;
                if (wide) (*wide)[i] = tf;
            }
        }
        if (cache) cache->generation = 0;
    }
};

struct Hit {
    Id doc;
    double value;
};

static bool better(const Hit &a, const Hit &b) {
    return a.value > b.value || (a.value == b.value && a.doc < b.doc);
}

struct Index {
    // References to unordered_map elements remain valid across a rehash.
    std::unordered_map<std::string, Term> terms;
    // Direct-mapped caches only during append-only loading. Compare full keys
    // on a hit. Drop the caches before deletions can invalidate a pointer.
    static constexpr int cache_bits = 18;
    struct Slot { uint64_t code; Term *term; };
    std::vector<Slot> characters;
    std::vector<Term *> singles;
    std::vector<Term *> vocabulary;
    std::vector<Id> lengths;
    std::vector<double> scores;
    uint64_t total = 0, generation = 1, query = 0;
    size_t dense_bytes = 0;
    Id live = 0, next_term = 0;
    bool loading = true;
    bool failed = false;

    Term *find(std::string name, Kind type, bool insert) {
        auto it = terms.find(name);
        if (it != terms.end()) return &it->second;
        if (!insert) return nullptr;
        if (loading && next_term == 16384) terms.reserve(131072);
        if (next_term == missing) throw std::overflow_error("too many terms");
        it = terms.try_emplace(std::move(name), next_term++, type).first;
        it->second.name = &it->first;
        return &it->second;
    }

    Term *word(std::string_view word, bool insert) {
        if (!loading) return find(std::string(word), Kind::Word, insert);
        if (vocabulary.empty()) vocabulary.resize(1u << cache_bits);
        auto &slot = vocabulary[std::hash<std::string_view>{}(word) & (vocabulary.size()-1)];
        if (slot && *slot->name == word) return slot;
        return slot = find(std::string(word), Kind::Word, insert);
    }

    static bool hangul(Py_UCS4 c) { return 0xac00 <= c && c <= 0xd7a3; }

    Term *character(Py_UCS4 a, Py_UCS4 b, bool insert) {
        // Fixed-width in-memory key. The zero low byte separates it from 'w' words.
        uint64_t code = key(a, b) << 8;
        const auto type = hangul(a) ? Kind::Hangul : b ? Kind::Pair : Kind::Character;
        if (loading && !b && a < 65536) {
            if (singles.empty()) singles.resize(65536);
            auto &entry = singles[a];
            if (!entry)
                entry = find(std::string(reinterpret_cast<const char *>(&code), sizeof code), type, insert);
            return entry;
        }
        Slot *slot = nullptr;
        if (loading) {
            if (characters.empty()) characters.resize(1u << cache_bits);
            const auto bin = ((uint64_t{a} << 21) | b) * 11400714819323198485ULL;
            slot = &characters[bin >> (64 - cache_bits)];
            if (slot->code == code && slot->term) return slot->term;
        }
        auto *t = find(std::string(reinterpret_cast<const char *>(&code), sizeof code), type, insert);
        if (slot) *slot = {code, t};
        return t;
    }

    // Generate CJK features without allocating an intermediate Python
    // string for each character pair.
    template<class Emit>
    Id walk(PyObject *runs, bool searching, bool insert, Emit emit) {
        if (runs == Py_None) return missing;
        if (!PyList_CheckExact(runs)) throw std::invalid_argument("expected a list of runs");
        uint64_t count = 0;
        bool extra = false;
        for (Py_ssize_t i = 0; i < PyList_GET_SIZE(runs); ++i) {
            auto *s = PyList_GET_ITEM(runs, i);
            if (!PyUnicode_CheckExact(s) || !PyUnicode_GET_LENGTH(s))
                throw std::invalid_argument("invalid text run");
            const auto n = PyUnicode_GET_LENGTH(s);
            const auto kind = PyUnicode_KIND(s);
            const auto data = PyUnicode_DATA(s);
            Py_UCS4 left = PyUnicode_READ(kind, data, 0);
            if (left == 'w') {
                Py_ssize_t size;
                const char *utf8 = PyUnicode_AsUTF8AndSize(s, &size);
                if (!utf8) throw std::invalid_argument("invalid UTF-8 word");
                emit(word(std::string_view(utf8, size), insert));
                ++count;
                continue;
            }
            if (!searching || n == 1) {
                for (Py_ssize_t j = 0; j < n; ++j)
                    emit(character(PyUnicode_READ(kind, data, j), 0, insert));
                count += n;
            }
            for (Py_ssize_t j = 1; j < n; ++j) {
                auto right = PyUnicode_READ(kind, data, j);
                emit(character(left, right, insert));
                extra |= !hangul(left);
                left = right;
            }
            count += n - 1;
        }
        if (searching && extra) {
            for (Py_ssize_t i = 0; i < PyList_GET_SIZE(runs); ++i) {
                auto *s = PyList_GET_ITEM(runs, i);
                if (PyUnicode_READ_CHAR(s, 0) == 'w') continue;
                for (Py_ssize_t j = 1; j < PyUnicode_GET_LENGTH(s); ++j) {
                    auto a = PyUnicode_READ_CHAR(s, j - 1);
                    if (!hangul(a)) {
                        emit(character(a, 0, false));
                        emit(character(PyUnicode_READ_CHAR(s, j), 0, false));
                    }
                }
            }
        }
        if (count >= missing) throw std::overflow_error("document too long");
        return static_cast<Id>(count);
    }

    // Each adjacent pair is a set membership, even when it appears twice.
    // Apply the symmetric difference before any term can be erased.
    struct Edge {
        Term *left;
        Id right;
        unsigned state;  // 1 = old, 2 = new, 3 = present in both
        uint64_t id() const { return key(left->ordinal, right); }
    };

    static void update_pairs(Id doc, std::vector<Edge> &edges) {
        std::sort(edges.begin(), edges.end(),
                  [](const Edge &a, const Edge &b) { return a.id() < b.id(); });
        for (size_t j = 0; j < edges.size();) {
            const auto &edge = edges[j++];
            unsigned state = edge.state;
            while (j < edges.size() && edges[j].id() == edge.id()) state |= edges[j++].state;
            if (state != 3) edge.left->pair(edge.right, doc, state == 2);
        }
    }

    Id visit(Id doc, PyObject *runs, bool adding, std::vector<Term *> &touched,
             std::vector<Edge> &edges) {
        Term *left = nullptr;
        return walk(runs, false, adding, [&](Term *t) {
            if (!t) throw std::invalid_argument("unknown previous term");
            if (!t->before && !t->after) touched.push_back(t);
            ++(adding ? t->after : t->before);
            if (t->type != Kind::Word) {
                left = nullptr;
            } else {
                if (left) {
                    if (loading) left->pairs.push_back(key(t->ordinal, doc));
                    else edges.push_back({left, t->ordinal, adding ? 2u : 1u});
                }
                left = t;
            }
        });
    }

    void change(Id doc, PyObject *old_doc, PyObject *new_doc) {
        const bool append = doc == lengths.size();
        if (doc > lengths.size() || doc == missing || append != (old_doc == Py_None)
            || (loading && !append) || (!loading && append && new_doc == Py_None))
            throw std::invalid_argument("inconsistent document ID");
        std::vector<Term *> touched;
        std::vector<Edge> edges;
        const Id old = visit(doc, old_doc, false, touched, edges);
        if (!append && lengths[doc] != old)
            throw std::invalid_argument("inconsistent document length");
        const Id current = visit(doc, new_doc, true, touched, edges);
        if (!edges.empty()) update_pairs(doc, edges);
        for (auto t : touched) {
            t->change(doc);
            if (t->rows.empty()) {
                dense_bytes -= t->dense_bytes();
                terms.erase(terms.find(*t->name));
            }
        }
        if (doc == lengths.size()) lengths.push_back(current);
        else lengths[doc] = current;
        if (old != current) {
            if (old != missing) { total -= old; --live; }
            if (current != missing) { total += current; ++live; }
            // A different mean length (or document count) can affect every term.
            // Refresh only the lists used by a later query.
            ++generation;
        }
    }

    // Input has already passed CPython's strict block-wide UTF-8 check.
    // ASCII separators cannot occur inside a multibyte sequence.
    static Py_UCS4 next_char(std::string_view &s) {
        auto lead = static_cast<unsigned char>(s.front());
        if ((lead & 0xf0) == 0xe0) {
            auto value = ((lead & 15) << 12) | ((s[1] & 63) << 6) | (s[2] & 63);
            s.remove_prefix(3);
            return value;
        }
        s.remove_prefix(1);
        if (lead < 128) return lead;
        unsigned n = lead < 224 ? 1 : lead < 240 ? 2 : 3;
        Py_UCS4 value = lead & (63u >> n);
        for (unsigned i = 0; i < n; ++i) {
            value = (value << 6) | (s.front() & 63);
            s.remove_prefix(1);
        }
        return value;
    }

    // v1 uses only ASCII space as the run separator. As in _features(),
    // skip empty fields and keep other whitespace inside the current run.
    void load_row(std::string_view row) {
        const Id doc = static_cast<Id>(lengths.size());
        if (row.size() == 1 && row[0] == '\0') {
            lengths.push_back(missing);
            return;
        }
        Term *left = nullptr;
        uint64_t count = 0;
        while (!row.empty()) {
            if (row.front() == ' ') {
                row.remove_prefix(1);
                continue;
            }
            if (row.front() == 'w') {
                auto run = row.substr(0, row.find(' '));
                row.remove_prefix(run.size() + (run.size() < row.size()));
                auto *t = word(run, true);
                t->load(doc);
                if (left) left->pairs.push_back(key(t->ordinal, doc));
                left = t;
                ++count;
            } else {
                left = nullptr;
                auto a = next_char(row);
                character(a, 0, true)->load(doc);
                ++count;
                while (!row.empty() && row.front() != ' ') {
                    auto b = next_char(row);
                    character(b, 0, true)->load(doc);
                    character(a, b, true)->load(doc);
                    a = b;
                    count += 2;
                }
            }
        }
        if (count >= missing) throw std::overflow_error("document too long");
        lengths.push_back(static_cast<Id>(count));
        total += count;
        ++live;
    }

    Id load_block(std::string_view raw, Py_ssize_t count) {
        if (!loading || count < 1 || count > 32 || lengths.size() > missing - static_cast<Id>(count))
            throw std::invalid_argument("invalid block size or state");
        auto start = live;
        for (Py_ssize_t i = 0; i < count; ++i) {
            auto end = raw.find('\n');
            if ((end == raw.npos) != (i == count - 1))
                throw std::invalid_argument("invalid document block");
            load_row(raw.substr(0, end));
            if (end != raw.npos) raw.remove_prefix(end+1);
        }
        return live - start;
    }

    // Appends are already ordered by document. Stable counting passes
    // over just the right-hand term preserve that order within each group.
    void sort_pairs(std::vector<uint64_t> &pairs, std::vector<uint64_t> &scratch) {
        if (pairs.size() < 2048) {
            std::sort(pairs.begin(), pairs.end());
            return;
        }
        scratch.resize(pairs.size());
        auto *src = pairs.data(), *dst = scratch.data();
        for (unsigned shift = 0; shift < 32 && (next_term >> shift); shift += 9) {
            size_t bins[512] = {};
            auto bin = [shift](uint64_t x) { return (x >> (32 + shift)) & 511; };
            for (size_t i = 0; i < pairs.size(); ++i) ++bins[bin(src[i])];
            size_t offset = 0;
            for (auto &n : bins) {
                auto count = n;
                n = offset;
                offset += count;
            }
            for (size_t i = 0; i < pairs.size(); ++i) dst[bins[bin(src[i])]++] = src[i];
            std::swap(src, dst);
        }
        if (src != pairs.data()) std::copy_n(src, pairs.size(), pairs.data());
    }

    void finish() {
        if (!loading) throw std::invalid_argument("index already loaded");
        std::vector<uint64_t> scratch;
        for (auto &item : terms) {
            auto &t = item.second;
            if (t.pairs.size() > 1) {
                auto &pairs = t.pairs.expand();
                sort_pairs(pairs, scratch);
                pairs.erase(std::unique(pairs.begin(), pairs.end()), pairs.end());
            }
        }
        std::vector<Slot>().swap(characters);
        std::vector<Term *>().swap(singles);
        std::vector<Term *>().swap(vocabulary);
        loading = false;
    }

    void refresh(Term &t) {
        if (!t.cache) t.cache = std::make_unique<ScoreCache>();
        auto &cache = *t.cache;
        if (cache.generation == generation) return;
        const size_t df = t.rows.size();
        const double avg = total ? static_cast<double>(total) / live : 1.;
        const double raw = std::log((live - df + .5) / (df + .5));
        cache.idf = std::max(1e-6, raw);
        double idf = raw > 0 ? raw : 1e-6, k = 1.2, b = .75;
        // Same order of operations and FP32 rounding as evidence_weights.parameters
        // and ImpactIndex.build. The pair bonus uses the original IDF.
        switch (t.type) {
            case Kind::Word: idf = std::pow(idf, 1.25); k = .7; b = .9; break;
            case Kind::Hangul: k = .5; b = .9; break;
            case Kind::Character: idf *= .5; break;
            case Kind::Pair: break;
        }
        const auto n = lengths.size();
        // Dense lists use a single array addressed by document ID. Sparse
        // lists have one score per posting. Reuse either one across queries.
        const auto other_dense = dense_bytes - t.dense_bytes();
        const bool dense = df * 2 >= n && n <= (dense_limit - other_dense) / sizeof(float);
        const size_t len = dense ? n : df;
        if (cache.dense != dense) {
            std::vector<float>(len).swap(cache.values);
        } else {
            cache.values.assign(len, 0.f);
        }
        cache.dense = dense;
        dense_bytes = other_dense + t.dense_bytes();
        const auto shift = t.wide ? 0 : 8;
        for (size_t j = 0; j < df; ++j) {
            const Id p = t.rows[j];
            const Id doc = p >> shift;
            const Id freq = t.wide ? (*t.wide)[j] : p & 255;
            const double norm = k * (1 - b + b * lengths[doc] / avg);
            cache.values[dense ? doc : j] = static_cast<float>(idf * ((freq * (k + 1)) / (freq + norm)));
        }
        cache.generation = generation;
    }

    std::vector<Hit> rank(PyObject *features, size_t k) {
        if (loading) throw std::invalid_argument("unfinished index");
        if (!k || !live) return {};
        ++query;
        std::vector<Term *> selected;
        std::vector<std::pair<Term *, Term *>> bonus;
        std::unordered_set<uint64_t> seen;
        Term *left = nullptr;
        walk(features, true, false, [&](Term *t) {
            if (t && t->seen != query) {
                refresh(*t);
                selected.push_back(t);
                t->seen = query;
            }
            if (!t || t->type != Kind::Word) left = nullptr;
            else {
                if (left && !left->pairs.empty() && seen.insert(key(left->ordinal, t->ordinal)).second)
                    bonus.emplace_back(left, t);
                left = t;
            }
        });
        if (selected.empty()) return {};
        // A single selective term already has final scores in document order.
        const size_t sparse_limit = lengths.size() / 32;
        if (selected.size() == 1 && bonus.empty() && selected[0]->rows.size() <= sparse_limit) {
            const auto &t = *selected[0];
            const auto shift = t.wide ? 0 : 8;
            std::vector<Hit> hits;
            hits.reserve(t.rows.size());
            size_t j = 0;
            for (const auto p : t.rows) hits.push_back({p >> shift, t.cache->values[j++]});
            k = std::min(k, hits.size());
            std::partial_sort(hits.begin(), hits.begin() + k, hits.end(), better);
            hits.resize(k);
            return hits;
        }
        // For a selective OR, reset and rank only IDs in its posting lists.
        // A previous broad query can leave arbitrary scores in this buffer.
        size_t postings = 0;
        for (auto *t : selected) postings += t->rows.size();
        const bool sparse = postings <= sparse_limit;
        std::vector<Id> candidates;
        if (sparse) {
            scores.resize(lengths.size());
            candidates.reserve(postings);
            for (auto *t : selected) {
                const auto shift = t->wide ? 0 : 8;
                for (const auto &p : t->rows) scores[p >> shift] = 0.;
            }
            for (auto *t : selected) {
                const auto shift = t->wide ? 0 : 8;
                size_t j = 0;
                for (const auto p : t->rows) {
                    const Id doc = p >> shift;
                    // Every term contribution is positive, including common terms.
                    if (scores[doc] == 0.) candidates.push_back(doc);
                    scores[doc] += t->cache->values[j++];
                }
            }
        } else {
            scores.assign(lengths.size(), 0.);
            for (auto *t : selected) {
                if (t->cache->dense) {
                    for (size_t j = 0; j < scores.size(); ++j) scores[j] += t->cache->values[j];
                } else {
                    const auto shift = t->wide ? 0 : 8;
                    size_t j = 0;
                    for (const auto p : t->rows) scores[p >> shift] += t->cache->values[j++];
                }
            }
        }
        for (auto [a, b] : bonus) {
            const auto &list = a->pairs;
            const double value = .375 * (a->cache->idf + b->cache->idf);
            auto it = std::lower_bound(list.begin(), list.end(), key(b->ordinal, 0));
            for (; it != list.end() && (*it >> 32) == b->ordinal; ++it)
                scores[static_cast<Id>(*it)] += value;
        }
        std::vector<Hit> best;
        k = std::min<size_t>(k, live);
        if (sparse || k > 64) {
            if (sparse) {
                best.reserve(candidates.size());
                for (Id id : candidates) best.push_back({id, scores[id]});
            } else {
                for (Id j = 0; j < scores.size(); ++j)
                    if (scores[j] > 0) best.push_back({j, scores[j]});
            }
            k = std::min(k, best.size());
            std::partial_sort(best.begin(), best.begin() + k, best.end(), better);
            best.resize(k);
            return best;
        }
        // IDs increase, so equal scores never displace an earlier hit.
        Hit top[64] = {};
        for (size_t j = 0; j < scores.size();) {
            const double floor = top[k-1].value;
            if (scores.size() - j >= 8) {
                const auto *s = scores.data() + j;
                const bool any = (s[0] > floor) | (s[1] > floor) | (s[2] > floor) | (s[3] > floor)
                               | (s[4] > floor) | (s[5] > floor) | (s[6] > floor) | (s[7] > floor);
                if (!any) { j += 8; continue; }
            }
            const size_t id = j++;
            if (scores[id] <= floor) continue;
            size_t p = k - 1;
            while (p && scores[id] > top[p-1].value) {
                top[p] = top[p-1];
                --p;
            }
            top[p] = {static_cast<Id>(id), scores[id]};
        }
        while (k && !top[k-1].value) --k;
        return std::vector<Hit>(top, top+k);
    }
};

static void release(PyObject *obj) {
    delete static_cast<Index *>(PyCapsule_GetPointer(obj, capsule));
}

static Index *get(PyObject *obj) {
    auto *idx = static_cast<Index *>(PyCapsule_GetPointer(obj, capsule));
    if (idx && idx->failed) {
        PyErr_SetString(PyExc_RuntimeError, "failed mutation, reopen the index");
        return nullptr;
    }
    return idx;
}

static PyObject *create(PyObject *, PyObject *) {
    try {
        auto idx = std::make_unique<Index>();
        auto *obj = PyCapsule_New(idx.get(), capsule, release);
        if (obj) idx.release();
        return obj;
    } catch (const std::bad_alloc &) {
        return PyErr_NoMemory();
    }
}

static PyObject *change(PyObject *, PyObject *args) {
    PyObject *obj, *old_doc, *new_doc;
    Py_ssize_t id;
    if (!PyArg_ParseTuple(args, "OnOO:change", &obj, &id, &old_doc, &new_doc)) return nullptr;
    auto *idx = get(obj);
    if (!idx) return nullptr;
    try {
        if (id < 0 || id >= missing) throw std::invalid_argument("document ID out of range");
        idx->change(static_cast<Id>(id), old_doc, new_doc);
        Py_RETURN_NONE;
    } catch (const std::bad_alloc &) {
        idx->failed = true;
        return PyErr_NoMemory();
    } catch (const std::exception &e) {
        idx->failed = true;
        PyErr_SetString(PyExc_ValueError, e.what());
        return nullptr;
    }
}

static PyObject *load_block(PyObject *, PyObject *args) {
    PyObject *obj, *data;
    Py_ssize_t count;
    if (!PyArg_ParseTuple(args, "OO!n:load_block", &obj, &PyBytes_Type, &data, &count))
        return nullptr;
    auto *idx = get(obj);
    if (!idx) return nullptr;
    const char *raw = PyBytes_AS_STRING(data);
    auto size = PyBytes_GET_SIZE(data);
    auto *checked = PyUnicode_DecodeUTF8(raw, size, "strict");
    if (!checked) {
        idx->failed = true;
        return nullptr;
    }
    Py_DECREF(checked);
    try {
        return PyLong_FromUnsignedLong(idx->load_block(std::string_view(raw, size), count));
    } catch (const std::bad_alloc &) {
        idx->failed = true;
        return PyErr_NoMemory();
    } catch (const std::exception &e) {
        idx->failed = true;
        PyErr_SetString(PyExc_ValueError, e.what());
        return nullptr;
    }
}

static PyObject *trim(PyObject *, PyObject *obj) {
    auto *idx = get(obj);
    if (!idx) return nullptr;
    try {
        idx->lengths.shrink_to_fit();
        for (auto &entry : idx->terms) {
            auto &term = entry.second;
            term.rows.shrink_to_fit();
            term.pairs.shrink_to_fit();
            if (term.cache) term.cache->values.shrink_to_fit();
            if (term.wide) term.wide->shrink_to_fit();
        }
        ++idx->generation;
        Py_RETURN_NONE;
    } catch (const std::bad_alloc &) {
        idx->failed = true;
        return PyErr_NoMemory();
    }
}

static PyObject *finish(PyObject *, PyObject *obj) {
    auto *idx = get(obj);
    if (!idx) return nullptr;
    try {
        idx->finish();
        Py_RETURN_NONE;
    } catch (const std::bad_alloc &) {
        idx->failed = true;
        return PyErr_NoMemory();
    } catch (const std::exception &e) {
        PyErr_SetString(PyExc_ValueError, e.what());
        return nullptr;
    }
}

static PyObject *rank(PyObject *, PyObject *args) {
    PyObject *obj, *features;
    Py_ssize_t k;
    if (!PyArg_ParseTuple(args, "OO!n:rank", &obj, &PyList_Type, &features, &k)) return nullptr;
    auto *idx = get(obj);
    if (!idx) return nullptr;
    try {
        auto best = idx->rank(features, k > 0 ? static_cast<size_t>(k) : 0);
        auto *out = PyList_New(static_cast<Py_ssize_t>(best.size()));
        if (!out) return nullptr;
        for (size_t j = 0; j < best.size(); ++j) {
            auto *item = Py_BuildValue("(Id)", best[j].doc, best[j].value);
            if (!item) { Py_DECREF(out); return nullptr; }
            PyList_SET_ITEM(out, static_cast<Py_ssize_t>(j), item);
        }
        return out;
    } catch (const std::bad_alloc &) {
        idx->failed = true;
        return PyErr_NoMemory();
    } catch (const std::exception &e) {
        PyErr_SetString(PyExc_ValueError, e.what());
        return nullptr;
    }
}

static PyMethodDef methods[] = {
    {"create", create, METH_NOARGS, "Start loading an index."},
    {"change", change, METH_VARARGS, "Load, replace, append or remove one analyzed document."},
    {"load_block", load_block, METH_VARARGS, "Append v1 rows from one UTF-8 block."},
    {"trim", trim, METH_O, "Release unused posting capacity."},
    {"finish", finish, METH_O, "Sort and deduplicate word pairs."},
    {"rank", rank, METH_VARARGS, "Rank analyzed terms and adjacency features."},
    {nullptr, nullptr, 0, nullptr}
};
static PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "indexpier._native", nullptr, -1, methods, nullptr, nullptr, nullptr, nullptr
};
} // namespace

PyMODINIT_FUNC PyInit__native() {
    return PyModule_Create(&module);
}
