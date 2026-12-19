FROM public.ecr.aws/amazonlinux/amazonlinux:2023

# Resolve wheels against the same libc/Python/RPM family as the EC2 host.
# This image runs only in GitHub Actions or local validation, not on production EC2.
COPY infra/bootstrap-ec2.sh /tmp/chagok/infra/bootstrap-ec2.sh
RUN bash /tmp/chagok/infra/bootstrap-ec2.sh --packages-only
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /workspace
