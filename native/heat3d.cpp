// heat3d: 3D transient heat equation on a graded voxel grid.
//
//     rho cp dT/dt = d/dx(kxy dT/dx) + d/dy(kxy dT/dy) + d/dz(kz dT/dz) + Q
//
// Finite volumes, so heat is conserved exactly. Layers may be micrometres thin, which rules out an
// explicit scheme; time stepping is SDIRK2 (implicit, L-stable, 2nd order). Each linear system is
// solved by conjugate gradients, preconditioned with a direct solve along every vertical column.
// Temperatures are the rise above room temperature. Reads a problem and commands from stdin and
// prints results to stdout; thermal/twin3d.py is the only caller. Has no Mac-only code.
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <string>
#include <vector>

using Vec = std::vector<double>;

namespace {
[[noreturn]] void fail(const char* why) { std::fprintf(stderr, "heat3d: %s\n", why); std::exit(1); }
template <class T> T get() { T v; if (!(std::cin >> v)) fail("unexpected end of input"); return v; }
double dot(const Vec& a, const Vec& b) { double s = 0; for (size_t i = 0; i < a.size(); ++i) s += a[i] * b[i]; return s; }
void axpy(double a, const Vec& x, Vec& y) { for (size_t i = 0; i < x.size(); ++i) y[i] += a * x[i]; }

struct Model {
    int nx, ny, nz, n;
    std::vector<int> mat;     // material of each cell, -1 = empty
    Vec gx, gy, gz;           // conductance (W/K) to the next cell in +x, +y, +z
    Vec gair, mass;           // conductance to the room (W/K), heat capacity (J/K)
    Vec src[2];               // share of heat input 0 (chip) and 1 (rest of the Mac), W per W

    int id(int i, int j, int k) const { return (k * ny + j) * nx + i; }

    void read() {
        nx = get<int>(); ny = get<int>(); nz = get<int>();
        if (nx < 1 || ny < 1 || nz < 1 || double(nx) * ny * nz > 5e6) fail("bad grid size");
        n = nx * ny * nz;
        Vec dx(nx), dy(ny), dz(nz), joint(nz);
        for (double& v : dx) v = get<double>();
        for (double& v : dy) v = get<double>();
        for (double& v : dz) v = get<double>();
        for (int k = 0; k + 1 < nz; ++k) joint[k] = get<double>();  // m2K/W between layer k and k+1
        int m = get<int>();
        Vec kxy(m), kz(m), rc(m); std::vector<int> input(m);
        for (int a = 0; a < m; ++a) { kxy[a] = get<double>(); kz[a] = get<double>(); rc[a] = get<double>(); input[a] = get<int>(); }
        double hbot = get<double>(), htop = get<double>();
        mat.resize(n);
        for (int& v : mat) { v = get<int>(); if (v < -1 || v >= m) fail("bad material"); }
        gx.assign(n, 0); gy = gz = gair = mass = src[0] = src[1] = gx;
        double vol[2] = {0, 0};
        for (int k = 0; k < nz; ++k) for (int j = 0; j < ny; ++j) for (int i = 0; i < nx; ++i) {
            int c = id(i, j, k), a = mat[c];
            if (a < 0) continue;
            double v = dx[i] * dy[j] * dz[k];
            mass[c] = rc[a] * v;
            if (input[a] >= 0) { src[input[a]][c] = v; vol[input[a]] += v; }
            auto series = [&](double area, double d1, double k1, double d2, double k2, double extra) {
                return area / (d1 / (2 * k1) + extra + d2 / (2 * k2)); };
            if (i + 1 < nx && mat[c + 1] >= 0) gx[c] = series(dy[j] * dz[k], dx[i], kxy[a], dx[i + 1], kxy[mat[c + 1]], 0);
            if (j + 1 < ny && mat[c + nx] >= 0) gy[c] = series(dx[i] * dz[k], dy[j], kxy[a], dy[j + 1], kxy[mat[c + nx]], 0);
            int up = c + nx * ny;
            if (k + 1 < nz && mat[up] >= 0) gz[c] = series(dx[i] * dy[j], dz[k], kz[a], dz[k + 1], kz[mat[up]], joint[k]);
            if (k == 0 && hbot > 0) gair[c] += dx[i] * dy[j] / (1 / hbot + dz[k] / (2 * kz[a]));
            if (k == nz - 1 && htop > 0) gair[c] += dx[i] * dy[j] / (1 / htop + dz[k] / (2 * kz[a]));
        }
        for (int s = 0; s < 2; ++s) if (vol[s] > 0) for (double& v : src[s]) v /= vol[s];
    }

    // y = K x, where K holds conduction and loss to the room
    void apply(const Vec& x, Vec& y) const {
        for (int c = 0; c < n; ++c) y[c] = gair[c] * x[c];
        const int nxy = nx * ny;
        for (int c = 0; c < n; ++c) {
            if (gx[c]) { double q = gx[c] * (x[c] - x[c + 1]); y[c] += q; y[c + 1] -= q; }
            if (gy[c]) { double q = gy[c] * (x[c] - x[c + nx]); y[c] += q; y[c + nx] -= q; }
            if (gz[c]) { double q = gz[c] * (x[c] - x[c + nxy]); y[c] += q; y[c + nxy] -= q; }
        }
    }
};

// Solves (alpha M + K) x = b.
class Solver {
public:
    Solver(const Model& m) : m_(m), diag_(m.n), low_(m.n), r_(m.n), z_(m.n), p_(m.n), ap_(m.n) {}
    void set(double alpha) {
        if (alpha == alpha_) return;
        alpha_ = alpha;
        const int nxy = m_.nx * m_.ny;
        for (int c = 0; c < m_.n; ++c) {
            if (m_.mat[c] < 0) { diag_[c] = 1; low_[c] = 0; continue; }
            int i = c % m_.nx, j = c / m_.nx % m_.ny;
            double d = alpha * m_.mass[c] + m_.gair[c] + m_.gx[c] + m_.gy[c] + m_.gz[c];
            if (i) d += m_.gx[c - 1];
            if (j) d += m_.gy[c - m_.nx];
            low_[c] = 0;
            if (c >= nxy && m_.gz[c - nxy]) {   // factor the column: L D L^T
                double g = m_.gz[c - nxy];
                d += g;
                low_[c] = -g / diag_[c - nxy];
                d -= g * g / diag_[c - nxy];
            }
            diag_[c] = d;
        }
    }
    void solve(const Vec& b, Vec& x) {
        m_.apply(x, ap_);
        for (int c = 0; c < m_.n; ++c) r_[c] = m_.mat[c] < 0 ? 0 : b[c] - ap_[c] - alpha_ * m_.mass[c] * x[c];
        const double goal = 1e-22 * dot(b, b) + 1e-300;
        precondition();
        p_ = z_;
        double rz = dot(r_, z_);
        for (int it = 0; it < 20000; ++it) {
            if (dot(r_, r_) <= goal) return;
            m_.apply(p_, ap_);
            for (int c = 0; c < m_.n; ++c) ap_[c] += alpha_ * m_.mass[c] * p_[c];
            double a = rz / dot(p_, ap_);
            axpy(a, p_, x); axpy(-a, ap_, r_);
            precondition();
            double next = dot(r_, z_), beta = next / rz;
            rz = next;
            for (int c = 0; c < m_.n; ++c) p_[c] = z_[c] + beta * p_[c];
        }
        if (dot(r_, r_) > 1e8 * goal) fail("linear solver did not converge");
    }
private:
    void precondition() {
        const int nxy = m_.nx * m_.ny;
        for (int c = 0; c < m_.n; ++c) z_[c] = r_[c] - (c >= nxy ? low_[c] * z_[c - nxy] : 0);
        for (int c = 0; c < m_.n; ++c) z_[c] /= diag_[c];
        for (int c = m_.n - 1 - nxy; c >= 0; --c) z_[c] -= low_[c + nxy] * z_[c + nxy];
    }
    const Model& m_;
    double alpha_ = -1;
    Vec diag_, low_, r_, z_, p_, ap_;
};

class Stepper {
public:
    Stepper(const Model& m, Solver& s) : m_(m), s_(s), t(m.n, 0.0), k1_(m.n), k2_(m.n), y_(m.n), b_(m.n), f_(m.n) {}
    // One SDIRK2 step with constant inputs. Returns the heat (J) lost to the room.
    double step(double dt, const double u[2]) {
        const double g = 1 - std::sqrt(0.5);
        for (int c = 0; c < m_.n; ++c) f_[c] = u[0] * m_.src[0][c] + u[1] * m_.src[1][c];
        s_.set(1 / (g * dt));
        stage(t, g * dt, k1_);
        double out = (1 - g) * dt * loss();
        Vec mid = t;
        axpy((1 - g) * dt, k1_, mid);
        stage(mid, g * dt, k2_);
        out += g * dt * loss();
        axpy((1 - g) * dt, k1_, t); axpy(g * dt, k2_, t);
        return out;
    }
    double loss() const { return dot(m_.gair, y_); }
private:
    void stage(const Vec& start, double h, Vec& k) {   // y = start + h k, M k = f - K y
        for (int c = 0; c < m_.n; ++c) b_[c] = f_[c] + m_.mass[c] / h * start[c];
        y_ = start;
        s_.solve(b_, y_);
        for (int c = 0; c < m_.n; ++c) k[c] = (y_[c] - start[c]) / h;
    }
    const Model& m_;
    Solver& s_;
public:
    Vec t;
private:
    Vec k1_, k2_, y_, b_, f_;
};

void print(const Vec& v) { for (double x : v) std::printf("%.9g ", x); std::printf("\n"); }

// Jacobi eigenvalue method for a small symmetric matrix. Columns of v become eigenvectors.
void eigen(std::vector<Vec>& a, std::vector<Vec>& v) {
    const int r = int(a.size());
    v.assign(r, Vec(r, 0)); for (int i = 0; i < r; ++i) v[i][i] = 1;
    for (int sweep = 0; sweep < 100; ++sweep) {
        double off = 0, on = 0;
        for (int p = 0; p < r; ++p) { on += a[p][p] * a[p][p]; for (int q = p + 1; q < r; ++q) off += a[p][q] * a[p][q]; }
        if (off <= 1e-30 * on) return;
        for (int p = 0; p < r; ++p) for (int q = p + 1; q < r; ++q) {
            if (a[p][q] == 0) continue;
            double th = (a[q][q] - a[p][p]) / (2 * a[p][q]);
            double t = (th >= 0 ? 1 : -1) / (std::fabs(th) + std::sqrt(th * th + 1)), c = 1 / std::sqrt(t * t + 1), s = t * c;
            for (int k = 0; k < r; ++k) { double x = a[k][p], y = a[k][q]; a[k][p] = c * x - s * y; a[k][q] = s * x + c * y; }
            for (int k = 0; k < r; ++k) { double x = a[p][k], y = a[q][k]; a[p][k] = c * x - s * y; a[q][k] = s * x + c * y; }
            for (int k = 0; k < r; ++k) { double x = v[k][p], y = v[k][q]; v[k][p] = c * x - s * y; v[k][q] = s * x + c * y; }
        }
    }
}

// Galerkin reduction: thousands of cells to a few modes, each a_i' = -rate_i a_i + b_i . inputs.
// The basis contains both exact steady states, so the reduced model settles at the full answer.
void reduce(const Model& m, Solver& solver, int want, double t_end) {
    std::vector<Vec> snaps;
    for (int s = 0; s < 2; ++s) {
        Vec x(m.n, 0.0);
        solver.set(0); solver.solve(m.src[s], x);
        snaps.push_back(x);
    }
    for (int s = 0; s < 2; ++s) {
        Stepper st(m, solver);
        double u[2] = {s == 0 ? 1.0 : 0.0, s == 1 ? 1.0 : 0.0}, t = 0;
        for (double mark = 0.01; mark < t_end; mark *= 1.6) {
            double dt = (mark - t) / 4;
            for (int i = 0; i < 4; ++i) st.step(dt, u);
            t = mark;
            snaps.push_back(st.t);
        }
    }
    std::vector<Vec> basis;
    Vec kv(m.n);
    double first = 0;
    std::vector<char> used(snaps.size(), 0);
    while (int(basis.size()) < want) {      // greedy: always add the worst-represented snapshot
        int pick = -1; double worst = 0;
        for (size_t i = 0; i < snaps.size(); ++i) {
            if (used[i]) continue;
            m.apply(snaps[i], kv);
            double e = dot(snaps[i], kv);
            if (basis.size() < 2 ? pick < 0 : e > worst) { worst = e; pick = int(i); }
        }
        if (basis.empty()) first = worst;
        if (pick < 0 || worst < 1e-13 * first) break;
        used[pick] = 1;
        Vec v = snaps[pick];
        for (int pass = 0; pass < 2; ++pass) for (auto& b : basis) { m.apply(b, kv); axpy(-dot(v, kv), b, v); }
        m.apply(v, kv);
        double norm = std::sqrt(dot(v, kv));
        for (double& x : v) x /= norm;
        m.apply(v, kv);
        for (size_t i = 0; i < snaps.size(); ++i) if (!used[i]) axpy(-dot(snaps[i], kv), v, snaps[i]);
        basis.push_back(v);
    }
    const int r = int(basis.size());
    std::vector<Vec> a(r, Vec(r)), w;
    for (int p = 0; p < r; ++p) for (int q = 0; q < r; ++q) {
        double s = 0;
        for (int c = 0; c < m.n; ++c) s += basis[p][c] * m.mass[c] * basis[q][c];
        a[p][q] = s;
    }
    eigen(a, w);
    std::printf("modes %d\n", r);
    for (int q = 0; q < r; ++q) {   // K-orthonormal basis, so rate = 1 / eigenvalue of M
        Vec phi(m.n, 0.0);
        for (int p = 0; p < r; ++p) axpy(w[p][q], basis[p], phi);
        std::printf("%.12g %.12g %.12g\n", 1 / a[q][q], dot(phi, m.src[0]) / a[q][q], dot(phi, m.src[1]) / a[q][q]);
        print(phi);
    }
}
}  // namespace

int main() {
    std::ios::sync_with_stdio(false);
    Model m; m.read();
    Solver solver(m);
    Stepper st(m, solver);
    std::string cmd;
    while (std::cin >> cmd) {
        if (cmd == "init") {
            double v = get<double>();
            for (int c = 0; c < m.n; ++c) st.t[c] = m.mat[c] < 0 ? 0 : v;
        } else if (cmd == "steady") {
            double a = get<double>(), b = get<double>();
            Vec f(m.n), x(m.n, 0.0);
            for (int c = 0; c < m.n; ++c) f[c] = a * m.src[0][c] + b * m.src[1][c];
            solver.set(0); solver.solve(f, x);
            std::printf("%.12g\n", dot(m.gair, x));
            print(x);
        } else if (cmd == "run") {              // steps, then: dt, inputs. Prints: chip mean, J lost, J stored
            for (int i = get<int>(); i > 0; --i) {
                double dt = get<double>(), u[2] = {get<double>(), 0}; u[1] = get<double>();
                double lost = st.step(dt, u);
                std::printf("%.12g %.12g %.12g\n", dot(st.t, m.src[0]), lost, dot(st.t, m.mass));
            }
        } else if (cmd == "field") print(st.t);
        else if (cmd == "reduce") { int r = get<int>(); double te = get<double>(); reduce(m, solver, r, te); }
        else fail("unknown command");
    }
}
