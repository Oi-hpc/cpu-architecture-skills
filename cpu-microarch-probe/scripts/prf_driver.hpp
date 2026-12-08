// Linux sweep driver. Ring, Measure, pin and walk are shared with probe.py.
#include "prf_table.hpp"

struct Segments {
    Ring ring;
    std::vector<Node *> boundaries;
    std::size_t index = 0, jump;

    Segments(unsigned kib, unsigned line, unsigned seed, unsigned steps)
        : ring(kib, line, seed, steps) {
        const auto interval = std::gcd(ring.count, std::size_t(steps));
        jump = steps / interval;
        Node *p = ring.head;
        for (std::size_t i = 0; i < ring.count; i += interval) {
            boundaries.push_back(p);
            p = walk(p, interval);
        }
        if (p != ring.head) throw std::runtime_error("ring verification failed");
    }
    Node *current() const { return boundaries[index]; }
    Node *advance() {
        index = (index + jump) % boundaries.size();
        return current();
    }
};

int main(int argc, char **argv) {
    try {
        if (argc != 6 || !pin(std::stoi(argv[1]))) throw std::runtime_error("CPU pin or argument failure");
        const unsigned steps = std::stoul(argv[2]), seed = std::stoul(argv[3]);
        const unsigned kib = std::stoul(argv[4]), line = std::stoul(argv[5]);
        Segments a(kib, line, seed, steps), b(kib, line, seed ^ 0x9e3779b9u, steps);
        unsigned id;
        while (std::cin >> id) {
            if (id >= std::size(prf_functions)) throw std::runtime_error("unknown kernel");
            auto kernel = prf_functions[id];
            kernel(a.current(), b.current(), 8); // Warm instruction path before the ROI.
            Measure timer;
            timer.begin();
            Pair result = kernel(a.current(), b.current(), steps);
            timer.end();
            Node *end_a = a.advance(), *end_b = b.advance();
            timer.emit(2ULL * steps, result.a == end_a && result.b == end_b);
        }
        return 0;
    } catch (const std::exception &err) {
        std::cerr << err.what() << "\n";
        return 2;
    }
}
