export const roleHome = (role) => {
    if (role === 'admin') return '/admin';
    if (role === 'recruiter') return '/recruiter';
    return '/dashboard';
};

export const roleLabel = (role) => {
    if (role === 'admin') return 'Administrator';
    if (role === 'recruiter') return 'Recruiter';
    return 'Candidate';
};
