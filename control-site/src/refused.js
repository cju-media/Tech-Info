// A "no" with a reason the person can read.
export class Refused extends Error {
    constructor(status, message) {
        super(message);
        this.status = status;
    }
}
