// In-memory inverse of the compressed document blocks in index.py.
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <list>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <variant>
#include <vector>

namespace {
using Id = uint32_t;
constexpr Id missing = std::numeric_limits<Id>::max();
constexpr size_t dense_limit = 16 * 1024 * 1024;
constexpr char capsule[] = "indexpier._native.Index";

// There is at most one row per document. Keep a single row inline,
// including an unpacked document ID of zero. Larger lists own the array
// directly, so the append loop can read its length without another pointer.
class Rows {
    std::unique_ptr<Id[]> data;
    Id count = 0, first_or_capacity = 0;

    void reserve(Id capacity) {
        auto next = std::unique_ptr<Id[]>(new Id[capacity]);
        std::copy_n(begin(), count, next.get());
        data = std::move(next);
        first_or_capacity = capacity;
    }

public:
    using value_type = Id;
    size_t size() const { return count; }
    bool empty() const { return !count; }
    Id *begin() { return data ? data.get() : &first_or_capacity; }
    const Id *begin() const { return data ? data.get() : &first_or_capacity; }
    Id *end() { return begin() + count; }
    const Id *end() const { return begin() + count; }
    Id &operator[](size_t i) { return begin()[i]; }
    Id &back() { return begin()[count - 1]; }

    void resize(size_t n) {
        if (n > missing) throw std::overflow_error("too many postings");
        if (n > (data ? first_or_capacity : 1)) reserve(static_cast<Id>(n));
        count = static_cast<Id>(n);
    }

    void push_back(Id value) {
        if (count == (data ? first_or_capacity : 1)) {
            if (count == missing) throw std::overflow_error("too many postings");
            const Id next = count <= missing / 2 ? count * 2 : missing;
            reserve(std::max<Id>(4, next));
        }
        begin()[count++] = value;
    }

    void insert(Id *where, Id value) {
        auto i = where - begin();
        push_back(value);
        auto p = begin() + i;
        std::move_backward(p, end() - 1, end());
        *p = value;
    }

    void erase(Id *where) {
        std::move(where + 1, end(), where);
        --count;
    }

    void shrink_to_fit() {
        if (!data || count == first_or_capacity) return;
        if (count > 1) reserve(count);
        else {
            first_or_capacity = count ? data[0] : 0;
            data.reset();
        }
    }
};

struct Term;
struct ScoreCache {
    std::list<Term *>::iterator position;  // Used only by a read-only snapshot.
    uint64_t generation = 0;
    double idf = 0;
    bool dense = false, external_pairs = false;
    std::vector<float> values;
};

// The word on the left owns the sorted (right word, document) keys.
// The high half identifies an interned word, independently of corpus size.
static uint64_t key(Id word, Id doc) {
    return (uint64_t{word} << 32) | doc;
}

// Keep the first edge inline, even when its endpoints need 32 bits.
// Most lists fit two 16-bit fields. A constant right-hand term only
// needs document IDs. Promote just one list if either property changes.
class Neighbors {
    struct Uniform {
        // Repeated phrases in consecutive documents need only [start, stop).
        // Materialize the IDs on the first gap or an edit inside the range.
        Id right, start, stop;
        std::vector<Id> docs;

        Uniform(Id word, Id first, Id next) : right(word), start(first), stop(first + 1) {
            append(next);
        }
        size_t size() const { return docs.empty() ? stop - start : docs.size(); }
        Id back() const { return docs.empty() ? stop - 1 : docs.back(); }

        template<class Emit>
        void each(Emit emit) const {
            if (docs.empty()) {
                for (Id i = start; i < stop; ++i) emit(i);
            } else {
                for (Id i : docs) emit(i);
            }
        }
        void expand() {
            if (!docs.empty()) return;
            docs.reserve(size() + 1);
            for (Id i = start; i < stop; ++i) docs.push_back(i);
        }
        void append(Id doc) {
            if (doc == back()) return;
            if (docs.empty() && doc == stop) ++stop;
            else {
                expand();
                docs.push_back(doc);
            }
        }
    };
    using Small = std::vector<Id>;
    using Large = std::vector<uint64_t>;
    using Storage = std::variant<Uniform, Small, Large>;
    uint64_t first = UINT64_MAX;  // Used only when many is null. Neither ID can be missing.
    std::unique_ptr<Storage> many;

    static bool fits(Id right, Id doc) { return (right | doc) <= UINT16_MAX; }
    static uint64_t unpack(Id x) { return key(x >> 16, x & UINT16_MAX); }

    void promote_uniform(Uniform &u, Id right, Id doc) {
        if (fits(right, doc) && fits(u.right, u.back())) {
            u.expand();
            for (auto &id : u.docs) id |= u.right << 16;
            auto values = std::move(u.docs);
            many->emplace<Small>(std::move(values));
        } else {
            widen();
        }
    }

public:
    size_t size() const {
        if (!many) return first != UINT64_MAX;
        if (auto *u = std::get_if<Uniform>(many.get())) return u->size();
        if (auto *small = std::get_if<Small>(many.get())) return small->size();
        return std::get<Large>(*many).size();
    }
    bool empty() const { return !size(); }
    void shrink_to_fit() {
        if (!many) return;
        if (auto *u = std::get_if<Uniform>(many.get())) u->docs.shrink_to_fit();
        else if (auto *small = std::get_if<Small>(many.get())) small->shrink_to_fit();
        else std::get<Large>(*many).shrink_to_fit();
    }

    Large &widen() {
        if (!many) {
            many = std::make_unique<Storage>(std::in_place_type<Large>);
            if (first != UINT64_MAX) std::get<Large>(*many).push_back(first);
        }
        if (auto *large = std::get_if<Large>(many.get())) return *large;
        Large values;
        values.reserve(2 * size());
        if (auto *u = std::get_if<Uniform>(many.get())) {
            u->each([&](Id i) { values.push_back(key(u->right, i)); });
        } else {
            for (Id x : std::get<Small>(*many)) values.push_back(unpack(x));
        }
        return many->emplace<Large>(std::move(values));
    }

    void append(Id right, Id doc) {
        if (!many) {
            if (first == UINT64_MAX) {
                first = key(right, doc);
                return;
            }
            auto old = static_cast<Id>(first >> 32), id = static_cast<Id>(first);
            if (old == right) {
                if (id != doc)
                    many = std::make_unique<Storage>(std::in_place_type<Uniform>, right, id, doc);
            } else if (fits(right, doc) && fits(old, id)) {
                many = std::make_unique<Storage>(Small{(old << 16) | id, (right << 16) | doc});
            } else {
                many = std::make_unique<Storage>(Large{first, key(right, doc)});
            }
            return;
        }
        if (auto *u = std::get_if<Uniform>(many.get())) {
            if (u->right == right) {
                u->append(doc);
                return;
            }
            promote_uniform(*u, right, doc);
        }
        auto *small = std::get_if<Small>(many.get());
        if (small && fits(right, doc)) small->push_back((right << 16) | doc);
        else widen().push_back(key(right, doc));
    }

    void change(Id right, Id doc, bool inserting) {
        auto update = [inserting](auto &v, auto value) {
            auto p = std::lower_bound(v.begin(), v.end(), value);
            if (p != v.end() && *p == value) {
                if (!inserting) v.erase(p);
            } else if (inserting) {
                v.insert(p, value);
            }
        };
        if (!many) {
            auto value = key(right, doc);
            if (first == value) {
                if (!inserting) first = UINT64_MAX;
            } else if (inserting) {
                // An edit may insert before the existing key. Start the
                // two-element list in sorted order, just as a bulk load does.
                if (first != UINT64_MAX && value < first) std::swap(first, value);
                append(static_cast<Id>(value >> 32), static_cast<Id>(value));
            }
            return;
        }
        if (auto *u = std::get_if<Uniform>(many.get())) {
            if (u->right == right) {
                if (inserting && doc > u->back()) return u->append(doc);
                u->expand();
                update(u->docs, doc);
                if (u->docs.empty()) { first = UINT64_MAX; many.reset(); }
                return;
            }
            promote_uniform(*u, right, doc);
        }
        auto *small = std::get_if<Small>(many.get());
        if (small && fits(right, doc)) update(*small, (right << 16) | doc);
        else update(widen(), key(right, doc));
    }

    template<class Sort>
    void finish(Sort sort) {
        if (!many) return;
        if (auto *small = std::get_if<Small>(many.get())) sort(*small);
        else if (auto *large = std::get_if<Large>(many.get())) sort(*large);
    }

    template<class Emit>
    void matches(Id right, Emit emit) const {
        if (!many) {
            if ((first >> 32) == right) emit(static_cast<Id>(first));
        } else if (auto *u = std::get_if<Uniform>(many.get())) {
            if (right == u->right) u->each(emit);
        } else if (auto *small = std::get_if<Small>(many.get())) {
            if (right > UINT16_MAX) return;
            auto p = std::lower_bound(small->begin(), small->end(), right << 16);
            for (; p != small->end() && (*p >> 16) == right; ++p) emit(*p & UINT16_MAX);
        } else {
            const auto &v = std::get<Large>(*many);
            auto p = std::lower_bound(v.begin(), v.end(), key(right, 0));
            for (; p != v.end() && (*p >> 32) == right; ++p) emit(static_cast<Id>(*p));
        }
    }

    const uint64_t *export_keys(std::vector<uint64_t> &buffer) const {
        if (!many) return &first;
        if (auto *large = std::get_if<Large>(many.get())) return large->data();
        buffer.clear();
        buffer.reserve(size());
        if (auto *u = std::get_if<Uniform>(many.get())) {
            u->each([&](Id i) { buffer.push_back(key(u->right, i)); });
        } else {
            for (Id x : std::get<Small>(*many)) buffer.push_back(unpack(x));
        }
        return buffer.data();
    }
};

enum class Kind { Word, Hangul, Character, Pair };

// Each reader uses the same score parameters and operation order. The word
// bonus uses the IDF before the exponent. Store a single normalization scale
// per family and document when the term frequency is one.
struct Norm {
    double k, b;
    double scale(Id frequency, Id length, double average) const {
        const double norm = k * (1 - b + b * length / average);
        return (frequency * (k + 1)) / (frequency + norm);
    }
};
constexpr Norm norms[] = {{.7, .9}, {.5, .9}, {1.2, .75}};

struct Weights {
    double idf, weight;
    Id family;

    Weights(Kind type, size_t live, size_t df) {
        const double raw = std::log((live - df + .5) / (df + .5));
        idf = raw > 0 ? raw : 1e-6;
        weight = idf;
        family = 2;
        switch (type) {
            case Kind::Word: weight = std::pow(weight, 1.25); family = 0; break;
            case Kind::Hangul: family = 1; break;
            case Kind::Character: weight *= .5; break;
            case Kind::Pair: break;
        }
    }
    float score(Id freq, Id length, double average) const {
        return static_cast<float>(weight * norms[family].scale(freq, length, average));
    }
};

struct Term {
    const std::string *name;
    Id ordinal;
    Kind type;
    Rows rows;
    std::unique_ptr<std::vector<Id>> wide;
    Neighbors pairs;
    std::unique_ptr<ScoreCache> cache;
    uint64_t seen = 0;
    Id before = 0, after = 0;

    Term(Id id, Kind type) : name(nullptr), ordinal(id), type(type) {}

    size_t dense_bytes() const {
        return cache && cache->dense ? cache->values.size() * sizeof(float) : 0;
    }

    // Append-only fast path. Reuse change() for wide counts and promotion.
    void load(Id doc) {
        // During the initial load, use the document number as the visit id.
        // It avoids an extra random access to read the previous posting.
        const bool repeated = seen == doc + 1;
        seen = doc + 1;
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

static std::vector<Hit> top_hits(const std::vector<double> &scores, size_t k,
                                 const std::vector<Id> *candidates = nullptr) {
    if (!k) return {};
    if (candidates || k > 64) {
        std::vector<Hit> best;
        if (candidates) {
            best.reserve(candidates->size());
            for (Id id : *candidates) best.push_back({id, scores[id]});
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

// SQLite returns owned bytes. Copy only after checking their size. Never
// dereference the bytes as a potentially misaligned array of IDs.
template<class Array>
static void copy_array(PyObject *raw, Array &out) {
    using T = typename Array::value_type;
    if (!PyBytes_CheckExact(raw) || PyBytes_GET_SIZE(raw) % sizeof(T))
        throw std::invalid_argument("invalid snapshot array");
    const size_t bytes = PyBytes_GET_SIZE(raw);
    out.resize(bytes / sizeof(T));
    if (bytes) std::memcpy(&out[0], PyBytes_AS_STRING(raw), bytes);
}

// Unsigned differences turn long, sorted posting runs into repeated values
// for the block compressor. Packed TF changes can wrap. Prefix sums restore
// the original bits before the posting checks run.
template<class T>
static const char *differences(const T *data, size_t n, std::vector<T> &buffer) {
    if (!n) return "";
    if (n == 1) return reinterpret_cast<const char *>(data);
    buffer.resize(n);
    buffer[0] = data[0];
    for (size_t j = 1; j < n; ++j) buffer[j] = data[j] - data[j-1];
    return reinterpret_cast<const char *>(buffer.data());
}

template<class Array>
static void restore(PyObject *raw, Array &out) {
    copy_array(raw, out);
    for (size_t i = 1; i < out.size(); ++i) out[i] += out[i-1];
}

struct PythonError {};
using Owned = std::unique_ptr<PyObject, decltype(&Py_DecRef)>;

struct Index {
    // References to unordered_map elements remain valid across a rehash.
    std::unordered_map<std::string, Term> terms;
    // Direct-mapped caches only during append-only loading. Compare full keys
    // on a hit. Drop the caches before deletions can invalidate a pointer.
    static constexpr int cache_bits = 18;
    struct Slot { uint64_t code; Term *term; };
    std::vector<Slot> characters;
    std::vector<Slot> short_words;
    std::vector<Term *> singles;
    std::vector<Term *> vocabulary;
    std::vector<Id> lengths;
    std::vector<double> scores;
    uint64_t total = 0, generation = 1, query = 0;
    size_t dense_bytes = 0;
    Id live = 0, next_term = 0;
    bool loading = true;
    bool failed = false;

    // The optional, immutable reader materializes exactly the same Term
    // objects. The mutable path never calls Python to resolve a term.
    bool frozen = false, busy = false;
    PyObject *lookup = nullptr;  // Borrowed only during rank().
    size_t cache_limit = 0, cached = 0;

    std::list<Term *> loaded;

    static size_t cost(const Term &t) {
        return 256 + t.name->size() + t.rows.size() * (t.wide ? 12 : 8) + t.pairs.size() * 8;
    }

    void read_pairs(PyObject *raw, std::vector<uint64_t> &pairs) const {
        restore(raw, pairs);
        uint64_t last = 0;
        for (size_t i = 0; i < pairs.size(); ++i) {
            auto pair = pairs[i];
            auto doc = static_cast<Id>(pair);
            if (doc >= lengths.size() || lengths[doc] == missing || (i && pair <= last))
                throw std::invalid_argument("invalid snapshot pair");
            last = pair;
        }
    }

    Term *fetch(std::string name, Kind type) {
        Owned record(PyObject_CallFunction(lookup, "y#", name.data(),
                                           static_cast<Py_ssize_t>(name.size())), Py_DecRef);
        if (!record) throw PythonError{};
        if (record.get() == Py_None) return nullptr;
        if (!PyTuple_CheckExact(record.get()) || PyTuple_GET_SIZE(record.get()) != 4)
            throw std::invalid_argument("invalid snapshot term");
        auto at = [&](int n) { return PyTuple_GET_ITEM(record.get(), n); };
        const auto ordinal = PyLong_AsUnsignedLong(at(0));
        if (PyErr_Occurred()) throw PythonError{};
        if (ordinal >= missing) throw std::invalid_argument("invalid term ID");
        Term t(static_cast<Id>(ordinal), type);
        restore(at(1), t.rows);
        if (!PyBytes_CheckExact(at(2))) throw std::invalid_argument("invalid frequency data");
        if (PyBytes_GET_SIZE(at(2))) {
            t.wide = std::make_unique<std::vector<Id>>();
            copy_array(at(2), *t.wide);
        }
        t.cache = std::make_unique<ScoreCache>();
        t.cache->external_pairs = at(3) == Py_None;
        if (!t.cache->external_pairs) read_pairs(at(3), t.pairs.widen());
        const auto n = t.rows.size();
        if (!n || n > live || (t.wide && t.wide->size() != n))
            throw std::invalid_argument("invalid posting count");
        Id previous = 0;
        for (size_t i = 0; i < n; ++i) {
            const auto doc = t.rows[i] >> (t.wide ? 0 : 8);
            const auto tf = t.wide ? (*t.wide)[i] : t.rows[i] & 255;
            if (doc >= lengths.size() || lengths[doc] == missing || !tf ||
                tf > lengths[doc] || (i && doc <= previous))
                throw std::invalid_argument("invalid snapshot posting");
            previous = doc;
        }
        // The budget covers postings and estimated per-term overhead.
        // Score buffers for dense words and query scratch are separate.
        auto it = terms.try_emplace(std::move(name), std::move(t)).first;
        it->second.name = &it->first;
        auto &term = it->second;
        term.cache->position = loaded.insert(loaded.end(), &term);
        cached += cost(term);
        return &it->second;
    }

    void release_cache() {
        // No eviction while the ranker still uses pointers into the table.
        while (frozen && cached > cache_limit && !loaded.empty()) {
            auto *t = loaded.front();
            loaded.pop_front();
            cached -= cost(*t);
            dense_bytes -= t->dense_bytes();
            terms.erase(terms.find(*t->name));
        }
    }

    Term *find(std::string name, Kind type, bool insert) {
        if (!insert || next_term == missing) {
            auto it = terms.find(name);
            if (it != terms.end()) {
                if (frozen) loaded.splice(loaded.end(), loaded, it->second.cache->position);
                return &it->second;
            }
            if (insert) throw std::overflow_error("too many terms");
            return lookup ? fetch(std::move(name), type) : nullptr;
        }
        auto [it, added] = terms.try_emplace(std::move(name), next_term, type);
        if (!added) return &it->second;
        auto &term = it->second;
        term.name = &it->first;
        ++next_term;
        // Grow early only once the vocabulary itself is large. Use actual
        // loaded rows, never an unchecked slot count read from disk.
        if (loading && next_term == 16384) terms.reserve(131072);
        if (loading && next_term == 262144 && lengths.size() >= 131072) {
            terms.reserve(1u << 20);
            terms.max_load_factor(1.25f);
        }
        return &term;
    }

    Term *word(std::string_view word, bool insert) {
        if (!loading) return find(std::string(word), Kind::Word, insert);
        if (vocabulary.empty()) vocabulary.resize(1u << cache_bits);
        auto &slot = vocabulary[std::hash<std::string_view>{}(word) & (vocabulary.size()-1)];
        if (slot && *slot->name == word) return slot;
        return slot = find(std::string(word), Kind::Word, insert);
    }

    // Every word starts with 'w'. Look for a space in the next eight bytes.
    // The first match is exact on little-endian hosts. A marker byte keeps
    // keys distinct even when noncanonical v1 words contain zero bytes.
    Term *load_word(std::string_view &row) {
        if (row.size() >= 9) {
            uint64_t bytes;
            std::memcpy(&bytes, row.data() + 1, sizeof bytes);
            const auto x = bytes ^ 0x2020202020202020ULL;
            const auto spaces = (x - 0x0101010101010101ULL) & ~x & 0x8080808080808080ULL;
            if (spaces) {
                const unsigned n = __builtin_ctzll(spaces) / 8;
                const auto marker = uint64_t{1} << (8*n);
                const auto code = (bytes & (marker - 1)) | marker;
                constexpr int bits = 15;
                if (short_words.empty()) short_words.resize(1u << bits);
                auto &slot = short_words[(code * 11400714819323198485ULL) >> (64 - bits)];
                if (slot.code != code)
                    slot = {code, find(std::string(row.data(), n + 1), Kind::Word, true)};
                row.remove_prefix(n + 2);
                return slot.term;
            }
        }
        auto run = row.substr(0, row.find(' '));
        row.remove_prefix(run.size() + (run.size() < row.size()));
        return word(run, true);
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
    template<class Source, class Emit>
    static Id walk(Source &source, PyObject *runs, bool searching, bool insert, Emit emit) {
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
                emit(source.word(std::string_view(utf8, size), insert));
                ++count;
                continue;
            }
            if (!searching || n == 1) {
                for (Py_ssize_t j = 0; j < n; ++j)
                    emit(source.character(PyUnicode_READ(kind, data, j), 0, insert));
                count += n;
            }
            for (Py_ssize_t j = 1; j < n; ++j) {
                auto right = PyUnicode_READ(kind, data, j);
                emit(source.character(left, right, insert));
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
                        emit(source.character(a, 0, false));
                        emit(source.character(PyUnicode_READ_CHAR(s, j), 0, false));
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
            if (state != 3) edge.left->pairs.change(edge.right, doc, state == 2);
        }
    }

    Id visit(Id doc, PyObject *runs, bool adding, std::vector<Term *> &touched,
             std::vector<Edge> &edges) {
        Term *left = nullptr;
        return walk(*this, runs, false, adding, [&](Term *t) {
            if (!t) throw std::invalid_argument("unknown previous term");
            if (!t->before && !t->after) touched.push_back(t);
            ++(adding ? t->after : t->before);
            if (t->type != Kind::Word) {
                left = nullptr;
            } else {
                if (left) {
                    if (loading) left->pairs.append(t->ordinal, doc);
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
                auto *t = load_word(row);
                t->load(doc);
                if (left) left->pairs.append(t->ordinal, doc);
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
    template<class T>
    void sort_pairs(std::vector<T> &pairs, std::vector<T> &scratch) {
        if (pairs.size() < 256) {
            std::sort(pairs.begin(), pairs.end());
            return;
        }
        scratch.resize(pairs.size());
        auto *src = pairs.data(), *dst = scratch.data();
        constexpr unsigned bits = sizeof(T) * 4;  // The upper half is the right-hand word ID.
        for (unsigned shift = 0; shift < bits && (next_term >> shift); shift += 8) {
            size_t bins[256] = {};
            auto bin = [shift](T x) { return (x >> (bits + shift)) & 255; };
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
        std::vector<uint64_t> wide;
        std::vector<Id> narrow;
        for (auto &item : terms) {
            item.second.pairs.finish([&](auto &pairs) {
                if constexpr (sizeof(pairs[0]) == sizeof(Id)) sort_pairs(pairs, narrow);
                else sort_pairs(pairs, wide);
                pairs.erase(std::unique(pairs.begin(), pairs.end()), pairs.end());
            });
        }
        std::vector<Slot>().swap(characters);
        std::vector<Slot>().swap(short_words);
        std::vector<Term *>().swap(singles);
        std::vector<Term *>().swap(vocabulary);
        // Query visit IDs start above the document visit IDs from load().
        query = lengths.size();
        loading = false;
    }

    void refresh(Term &t) {
        if (!t.cache) t.cache = std::make_unique<ScoreCache>();
        auto &cache = *t.cache;
        if (cache.generation == generation) return;
        const size_t df = t.rows.size();
        const double avg = total ? static_cast<double>(total) / live : 1.;
        const Weights weights(t.type, live, df);
        cache.idf = std::max(1e-6, weights.idf);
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
            cache.values[dense ? doc : j] = weights.score(freq, lengths[doc], avg);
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
        walk(*this, features, true, false, [&](Term *t) {
            if (t && t->seen != query) {
                refresh(*t);
                selected.push_back(t);
                t->seen = query;
            }
            if (!t || t->type != Kind::Word) left = nullptr;
            else {
                if (left && (!left->pairs.empty() || left->cache->external_pairs) &&
                    seen.insert(key(left->ordinal, t->ordinal)).second)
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
        std::vector<uint64_t> block;
        for (auto [a, b] : bonus) {
            const double value = .375 * (a->cache->idf + b->cache->idf);
            if (!a->cache->external_pairs) {
                a->pairs.matches(b->ordinal, [&](Id doc) { scores[doc] += value; });
            } else {
                Owned raw(PyObject_CallFunction(lookup, "II", a->ordinal, b->ordinal), Py_DecRef);
                if (!raw) throw PythonError{};
                if (raw.get() == Py_None) continue;
                read_pairs(raw.get(), block);
                auto it = std::lower_bound(block.begin(), block.end(), key(b->ordinal, 0));
                for (; it != block.end() && (*it >> 32) == b->ordinal; ++it)
                    scores[static_cast<Id>(*it)] += value;
            }
        }
        return top_hits(scores, k, sparse ? &candidates : nullptr);
    }
};

static void release(PyObject *obj) {
    delete static_cast<Index *>(PyCapsule_GetPointer(obj, capsule));
}

static Index *get(PyObject *obj, bool allow_reader = false) {
    auto *idx = static_cast<Index *>(PyCapsule_GetPointer(obj, capsule));
    if (idx && (idx->busy || (idx->frozen && !allow_reader))) {
        PyErr_SetString(PyExc_RuntimeError, "snapshot is busy or read-only");
        return nullptr;
    }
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

// A Python SQLite callback can re-enter the extension. Keep the capsule
// alive on the argument stack and reject nested access to its term pointers.
struct CallbackScope {
    Index &index;
    CallbackScope(Index &idx, PyObject *lookup) : index(idx) {
        index.busy = true;
        index.lookup = lookup;
    }
    ~CallbackScope() {
        index.lookup = nullptr;
        index.busy = false;
        index.release_cache();
    }
};

static PyObject *hit_list(const std::vector<Hit> &best) {
    auto *out = PyList_New(static_cast<Py_ssize_t>(best.size()));
    if (!out) return nullptr;
    for (size_t j = 0; j < best.size(); ++j) {
        auto *item = Py_BuildValue("(Id)", best[j].doc, best[j].value);
        if (!item) { Py_DECREF(out); return nullptr; }
        PyList_SET_ITEM(out, static_cast<Py_ssize_t>(j), item);
    }
    return out;
}

#include "_mapped.hpp"

static PyObject *snapshot(PyObject *, PyObject *args) {
    PyObject *obj, *put, *put_block;
    if (!PyArg_ParseTuple(args, "OOO:snapshot", &obj, &put, &put_block)) return nullptr;
    auto idx = get(obj);
    if (!idx) return nullptr;
    if (idx->loading) {
        PyErr_SetString(PyExc_RuntimeError, "unfinished index");
        return nullptr;
    }
    CallbackScope guard(*idx, nullptr);
    try {
        // Insert in key order to keep the SQLite B-tree compact. Only the
        // pointer list and one record at a time require temporary storage.
        std::vector<const Term *> sorted;
        sorted.reserve(idx->terms.size());
        for (auto &entry : idx->terms) sorted.push_back(&entry.second);
        std::sort(sorted.begin(), sorted.end(),
                  [](auto a, auto b) { return *a->name < *b->name; });
        std::vector<Id> rows;
        std::vector<uint64_t> pairs, expanded;
        for (auto *t : sorted) {
            // A frequent word can have millions of right neighbors. Avoid
            // fetching the whole list for each word. Keep all occurrences of
            // a given right-hand word together so one lookup always suffices.
            constexpr size_t group = 256;
            const auto npairs = t->pairs.size();
            const auto *edges = t->pairs.export_keys(expanded);
            const bool split = npairs > 8192;
            if (split) {
                for (size_t start = 0; start < npairs;) {
                    size_t end = std::min(start + group, npairs);
                    while (end < npairs && (edges[end-1] >> 32) == (edges[end] >> 32)) ++end;
                    Owned ok(PyObject_CallFunction(put_block, "IIy#", t->ordinal,
                        static_cast<Id>(edges[end-1] >> 32), differences(edges+start, end-start, pairs),
                        static_cast<Py_ssize_t>((end-start) * sizeof(uint64_t))), Py_DecRef);
                    if (!ok) return nullptr;
                    start = end;
                }
            }
            Owned result(PyObject_CallFunction(put, "y#Iy#y#y#",
                t->name->data(), static_cast<Py_ssize_t>(t->name->size()), t->ordinal,
                differences(t->rows.begin(), t->rows.size(), rows),
                static_cast<Py_ssize_t>(t->rows.size() * sizeof(Id)),
                t->wide ? reinterpret_cast<const char *>(t->wide->data()) : "",
                static_cast<Py_ssize_t>(t->wide ? t->wide->size() * sizeof(Id) : 0),
                split ? nullptr : differences(edges, npairs, pairs),
                static_cast<Py_ssize_t>(split ? 0 : npairs * sizeof(uint64_t))), Py_DecRef);
            if (!result) return nullptr;
        }
        return PyBytes_FromStringAndSize(reinterpret_cast<const char *>(idx->lengths.data()),
                                         idx->lengths.size() * sizeof(Id));
    } catch (const std::bad_alloc &) {
        return PyErr_NoMemory();
    }
}

static PyObject *reader(PyObject *, PyObject *args) {
    PyObject *raw;
    Py_ssize_t limit, live;
    if (!PyArg_ParseTuple(args, "Onn:reader", &raw, &limit, &live)) return nullptr;
    try {
        auto idx = std::make_unique<Index>();
        copy_array(raw, idx->lengths);
        if (limit < 0 || idx->lengths.size() >= missing)
            throw std::invalid_argument("invalid snapshot size");
        for (const auto len : idx->lengths) {
            if (len == missing) continue;
            ++idx->live;
            idx->total += len;
        }
        if (live != idx->live) throw std::invalid_argument("invalid snapshot document count");
        idx->loading = false;
        idx->frozen = true;
        idx->cache_limit = static_cast<size_t>(limit);
        auto *obj = PyCapsule_New(idx.get(), capsule, release);
        if (obj) idx.release();
        return obj;
    } catch (const std::bad_alloc &) {
        return PyErr_NoMemory();
    } catch (const std::exception &e) {
        PyErr_SetString(PyExc_ValueError, e.what());
        return nullptr;
    }
}

static PyObject *rank(PyObject *, PyObject *args) {
    PyObject *obj, *features, *lookup = nullptr;
    Py_ssize_t k;
    if (!PyArg_ParseTuple(args, "OO!n|O:rank", &obj, &PyList_Type, &features, &k, &lookup))
        return nullptr;
    auto *idx = get(obj, true);
    if (!idx) return nullptr;
    if (idx->frozen != (lookup != nullptr)) {
        PyErr_SetString(PyExc_ValueError, "wrong reader mode");
        return nullptr;
    }
    CallbackScope guard(*idx, lookup);
    try {
        return hit_list(idx->rank(features, k > 0 ? static_cast<size_t>(k) : 0));
    } catch (const PythonError &) {
        return nullptr;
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
    {"write_mapped", mapped::write, METH_VARARGS, "Write a memory-mapped snapshot."},
    {"mapped_info", mapped::info, METH_VARARGS, "Validate the memory-mapped file header."},
    {"mapped_rank", mapped::rank, METH_VARARGS, "Read matching terms from a mapped snapshot."},
    {"snapshot", snapshot, METH_VARARGS, "Stream a read-only copy of the postings."},
    {"reader", reader, METH_VARARGS, "Open a read-only index with lazy term lookup."},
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
